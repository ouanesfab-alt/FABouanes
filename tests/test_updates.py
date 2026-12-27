"""Unit and integration tests for FABouanes GitHub updates & admin menu replacement."""

from __future__ import annotations

import json
import re
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from app.modules.admin import update_service


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["git"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_is_official_remote_accepts_only_official_repo():
    assert update_service.is_official_remote("https://github.com/ouanesfab-alt/FABouanes.git") is True
    assert update_service.is_official_remote("https://github.com/ouanesfab-alt/FABouanes") is True
    assert update_service.is_official_remote("git@github.com:ouanesfab-alt/FABouanes.git") is True
    assert update_service.is_official_remote("https://github.com/attacker/FABouanes.git") is False
    assert update_service.is_official_remote("https://evil.example/ouanesfab-alt/FABouanes.git") is False


def test_check_for_updates_git_available_dirty_and_wrong_branch(tmp_path):
    (tmp_path / ".git").mkdir()
    update_service.clear_update_cache()

    def make_runner(branch="main", status="", behind="2"):
        def _fake(args, repo_dir, timeout=15):
            cmd = " ".join(args)
            if cmd == "remote get-url origin":
                return _cp("https://github.com/ouanesfab-alt/FABouanes.git\n")
            if cmd == "branch --show-current":
                return _cp(f"{branch}\n")
            if cmd == "rev-parse --short HEAD":
                return _cp("1111111\n")
            if cmd == "status --porcelain":
                return _cp(status)
            if cmd == "fetch --quiet origin main":
                return _cp()
            if cmd == "rev-parse --short origin/main":
                return _cp("2222222\n")
            if cmd == "log -1 --format=%s%n%cI origin/main":
                return _cp("feat: update\n2026-12-27T12:00:00Z\n")
            if cmd == "rev-list --count HEAD..origin/main":
                return _cp(f"{behind}\n")
            if cmd == "log --oneline -n 10 HEAD..origin/main":
                return _cp("2222222 feat: update\n111aaaa fix: minor\n")
            return _cp()

        return _fake

    # Clean main with 2 commits behind -> update_available & can_apply
    with patch.object(update_service, "_run_git", side_effect=make_runner(branch="main", status="", behind="2")):
        res = update_service.check_for_updates(tmp_path, force=True)
    assert res["update_available"] is True
    assert res["can_apply"] is True
    assert res["commits_behind"] == 2
    assert len(res["pending_commits"]) == 2

    # Cached response returns same result without running git
    with patch.object(update_service, "_run_git", side_effect=AssertionError("should use cache")):
        cached = update_service.check_for_updates(tmp_path, force=False)
    assert cached["remote_sha"] == "2222222"

    # Dirty working tree blocks automatic apply
    with patch.object(update_service, "_run_git", side_effect=make_runner(branch="main", status=" M app.py\n", behind="2")):
        dirty = update_service.check_for_updates(tmp_path, force=True)
    assert dirty["update_available"] is True
    assert dirty["has_local_changes"] is True
    assert dirty["can_apply"] is False

    # Non-main branch blocks automatic apply
    with patch.object(update_service, "_run_git", side_effect=make_runner(branch="gemini/frontend", status="", behind="2")):
        other = update_service.check_for_updates(tmp_path, force=True)
    assert other["update_available"] is True
    assert other["can_apply"] is False

    # Already up to date
    with patch.object(update_service, "_run_git", side_effect=make_runner(branch="main", status="", behind="0")):
        up = update_service.check_for_updates(tmp_path, force=True)
    assert up["update_available"] is False
    assert up["can_apply"] is False


def test_check_for_updates_archive_and_errors(tmp_path):
    update_service.clear_update_cache()
    fake_resp = MagicMock()
    fake_resp.read.return_value = json.dumps(
        {
            "sha": "abcdef1234567890",
            "commit": {"message": "Release v2.5\nDetails", "committer": {"date": "2026-12-27T10:00:00Z"}},
        }
    ).encode("utf-8")
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.__exit__.return_value = None

    with patch("app.modules.admin.update_service.urllib.request.urlopen", return_value=fake_resp):
        res = update_service.check_for_updates(tmp_path, force=True)
    assert res["mode"] == "archive"
    assert res["remote_sha"] == "abcdef1"
    assert res["update_available"] is True
    assert res["can_apply"] is False

    # Non-official remote rejected
    (tmp_path / ".git").mkdir()
    with patch.object(update_service, "_run_git", return_value=_cp("https://github.com/other/repo.git\n")):
        bad_remote = update_service.check_for_updates(tmp_path, force=True)
    assert bad_remote["error"] != ""
    assert bad_remote["can_apply"] is False

    # Fetch error handled cleanly
    def _fetch_fail(args, repo_dir, timeout=15):
        if args[:2] == ["remote", "get-url"]:
            return _cp("https://github.com/ouanesfab-alt/FABouanes.git\n")
        if args[0] == "fetch":
            return _cp(stderr="network error", returncode=128)
        return _cp("main\n")

    with patch.object(update_service, "_run_git", side_effect=_fetch_fail):
        err = update_service.check_for_updates(tmp_path, force=True)
    assert "network error" in err["error"]


def test_apply_github_update_guards_and_fast_forward(tmp_path):
    with pytest.raises(update_service.UpdateError, match="dépôt Git"):
        update_service.apply_github_update(tmp_path)

    (tmp_path / ".git").mkdir()

    # Wrong remote
    with patch.object(update_service, "_run_git", return_value=_cp("https://github.com/evil/fork.git\n")):
        with pytest.raises(update_service.UpdateError, match="officiel"):
            update_service.apply_github_update(tmp_path)

    # Dirty tree conflict
    def _dirty(args, repo_dir, timeout=15):
        if args[:2] == ["remote", "get-url"]:
            return _cp("https://github.com/ouanesfab-alt/FABouanes.git\n")
        if args[:2] == ["branch", "--show-current"]:
            return _cp("main\n")
        if args[:2] == ["status", "--porcelain"]:
            return _cp(" M file.py\n")
        return _cp()

    with patch.object(update_service, "_run_git", side_effect=_dirty):
        with pytest.raises(update_service.UpdateConflictError, match="modifications locales"):
            update_service.apply_github_update(tmp_path)

    # Successful fast-forward update
    state = {"sha": "1111111"}

    def _ok(args, repo_dir, timeout=15):
        cmd = " ".join(args)
        if cmd == "remote get-url origin":
            return _cp("https://github.com/ouanesfab-alt/FABouanes.git\n")
        if cmd == "branch --show-current":
            return _cp("main\n")
        if cmd == "status --porcelain":
            return _cp("")
        if cmd == "rev-parse --short HEAD":
            return _cp(f"{state['sha']}\n")
        if cmd == "fetch --quiet origin main":
            return _cp()
        if cmd == "rev-list --count HEAD..origin/main":
            return _cp("3\n")
        if cmd == "merge --ff-only origin/main":
            state["sha"] = "3333333"
            return _cp()
        return _cp()

    with patch.object(update_service, "_run_git", side_effect=_ok):
        done = update_service.apply_github_update(tmp_path)
    assert done["success"] is True
    assert done["before_sha"] == "1111111"
    assert done["after_sha"] == "3333333"
    assert done["updated_commits"] == 3
    assert done["restart_required"] is True


@pytest.mark.integration
def test_updates_routes_and_admin_menu_replaces_password(erp_client):
    page = erp_client.get("/agenda")
    assert page.status_code == 200
    assert 'id="navUpdatesBtn"' in page.text
    assert 'id="drawerUpdatesBtn"' in page.text
    assert 'id="navUpdateDot"' in page.text
    assert 'id="drawerUpdateDot"' in page.text
    assert 'id="userMenuUpdateDot"' in page.text
    assert 'id="updatesModal"' in page.text
    assert "Mot de passe</a>" not in page.text
    assert ">Mot de\n              passe</a>" not in page.text

    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    with patch("app.modules.reports.web.get_current_user", return_value=None):
        assert erp_client.get("/updates/api/check").status_code == 401
        assert erp_client.post("/updates/api/apply", data={"csrf_token": token}).status_code == 401

    with patch("app.modules.reports.web.get_current_user", return_value={"id": 2, "username": "op", "role": "operator"}):
        assert erp_client.get("/updates/api/check").status_code == 403
        assert erp_client.post("/updates/api/apply", data={"csrf_token": token}).status_code == 403

    fake_status = {
        "app_version": "2.3.0",
        "repo_url": "https://github.com/ouanesfab-alt/FABouanes",
        "mode": "git",
        "branch": "main",
        "local_sha": "1111111",
        "remote_sha": "2222222",
        "commits_behind": 1,
        "pending_commits": ["2222222 feat: new"],
        "update_available": True,
        "has_local_changes": False,
        "can_apply": True,
        "message": "1 mise à jour disponible.",
        "error": "",
    }
    with patch("app.modules.admin.update_service.check_for_updates", return_value=fake_status):
        chk = erp_client.get("/updates/api/check?force=1")
    assert chk.status_code == 200
    assert chk.json()["update_available"] is True

    with patch("app.modules.admin.update_service.apply_github_update", side_effect=update_service.UpdateConflictError("sale")):
        assert erp_client.post("/updates/api/apply", data={"csrf_token": token}).status_code == 409
    with patch("app.modules.admin.update_service.apply_github_update", side_effect=update_service.UpdateError("bad")):
        assert erp_client.post("/updates/api/apply", data={"csrf_token": token}).status_code == 400
    with patch("app.modules.admin.update_service.apply_github_update", side_effect=RuntimeError("boom")):
        assert erp_client.post("/updates/api/apply", data={"csrf_token": token}).status_code == 500
    with patch(
        "app.modules.admin.update_service.apply_github_update",
        return_value={"success": True, "before_sha": "1111111", "after_sha": "2222222", "updated_commits": 1, "message": "OK"},
    ):
        ok = erp_client.post("/updates/api/apply", data={"csrf_token": token})
    assert ok.status_code == 200
    assert ok.json()["after_sha"] == "2222222"


def test_update_service_full_edge_branches(tmp_path):
    import urllib.error

    # _default_repo_dir points to repo root containing pyproject.toml
    assert (update_service._default_repo_dir() / "pyproject.toml").exists()

    # _run_git executes real non-destructive git version check & hides Windows console
    ver = update_service._run_git(["--version"], tmp_path)
    assert ver.returncode == 0 and "git version" in ver.stdout.lower()

    captured: dict = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return _cp("ok\n")

    with patch("app.modules.admin.update_service.subprocess.run", side_effect=_fake_run):
        update_service._run_git(["status", "--porcelain"], tmp_path)
    assert captured["shell"] is False
    assert captured["stdin"] == subprocess.DEVNULL
    assert captured["env"]["GIT_TERMINAL_PROMPT"] == "0"
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        assert captured["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert captured["startupinfo"].wShowWindow == subprocess.SW_HIDE
    with patch("app.modules.admin.update_service.sys.platform", "linux"):
        assert update_service._hidden_subprocess_kwargs() == {}

    # Archive mode network failure returns friendly error
    update_service.clear_update_cache()
    with patch(
        "app.modules.admin.update_service.urllib.request.urlopen",
        side_effect=urllib.error.URLError("no network"),
    ):
        arch_err = update_service.check_for_updates(tmp_path, force=True)
    assert arch_err["mode"] == "archive"
    assert "GitHub" in arch_err["error"]

    # Git TimeoutExpired / FileNotFoundError caught cleanly
    (tmp_path / ".git").mkdir()
    with patch.object(
        update_service,
        "_run_git",
        side_effect=subprocess.TimeoutExpired(cmd="git", timeout=15),
    ):
        to_err = update_service.check_for_updates(tmp_path, force=True)
    assert "expiré" in to_err["error"]

    # apply_github_update edge errors: wrong branch, status error, fetch error, already up to date, ff-only fail
    def _make_apply_fake(branch="main", status_rc=0, status_out="", fetch_rc=0, behind="1", merge_rc=0):
        def _fake(args, repo_dir, timeout=15):
            cmd = " ".join(args)
            if cmd == "remote get-url origin":
                return _cp("https://github.com/ouanesfab-alt/FABouanes.git\n")
            if cmd == "branch --show-current":
                return _cp(f"{branch}\n")
            if cmd == "status --porcelain":
                return _cp(stdout=status_out, returncode=status_rc)
            if cmd == "rev-parse --short HEAD":
                return _cp("aaaa111\n")
            if cmd == "fetch --quiet origin main":
                return _cp(stderr="fetch fail" if fetch_rc else "", returncode=fetch_rc)
            if cmd == "rev-list --count HEAD..origin/main":
                return _cp(f"{behind}\n")
            if cmd == "merge --ff-only origin/main":
                return _cp(stderr="diverged" if merge_rc else "", returncode=merge_rc)
            return _cp()

        return _fake

    with patch.object(update_service, "_run_git", side_effect=_make_apply_fake(branch="feature/x")):
        with pytest.raises(update_service.UpdateConflictError, match="branche"):
            update_service.apply_github_update(tmp_path)

    with patch.object(update_service, "_run_git", side_effect=_make_apply_fake(status_rc=128)):
        with pytest.raises(update_service.UpdateError, match="état local"):
            update_service.apply_github_update(tmp_path)

    with patch.object(update_service, "_run_git", side_effect=_make_apply_fake(fetch_rc=128)):
        with pytest.raises(update_service.UpdateError, match="fetch fail"):
            update_service.apply_github_update(tmp_path)

    with patch.object(update_service, "_run_git", side_effect=_make_apply_fake(behind="0")):
        same = update_service.apply_github_update(tmp_path)
    assert same["already_up_to_date"] is True
    assert same["restart_required"] is False

    with patch.object(update_service, "_run_git", side_effect=_make_apply_fake(merge_rc=128)):
        with pytest.raises(update_service.UpdateConflictError, match="fast-forward"):
            update_service.apply_github_update(tmp_path)
