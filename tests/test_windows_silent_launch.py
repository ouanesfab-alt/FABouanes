"""Regression tests ensuring silent Windows launch without flashing cmd/console windows."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def test_vbs_launcher_bypasses_cmd_bat_and_uses_pythonw_directly():
    vbs = (ROOT / "FABOuanes.vbs").read_text(encoding="utf-8")
    code_lines = "\n".join(line for line in vbs.splitlines() if not line.lstrip().startswith("'"))
    assert "pythonw.exe" in code_lines
    assert "FindPythonW" in code_lines
    assert "shell.Exec" not in code_lines
    assert 'shell.Run """" & pywPath & """ """ & launcherPath & """"' in code_lines
    assert "WScript.Quit 0" in code_lines


def test_installer_prefers_vbs_over_bat_after_setup():
    bat = (ROOT / "FABOuanes.bat").read_text(encoding="utf-8")
    assert 'Start-Process -FilePath "wscript.exe" -ArgumentList "`"$launchVbs`""' in bat


def test_launcher_sub_kwargs_and_gpu_probe_hide_windows_console():
    src = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert '"-WindowStyle",\n                    "Hidden",' in src or '"-WindowStyle",\r\n                    "Hidden",' in src
    assert 'kwargs.setdefault("stdin", subprocess.DEVNULL)' in src
    assert "STARTUPINFO" in src
    assert "STARTF_USESHOWWINDOW" in src
    assert "SW_HIDE" in src


def test_mobile_connect_tailscale_probe_hides_windows_console():
    from app.utils import mobile_connect

    captured: dict = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")

    with (
        patch("app.utils.mobile_connect.os.name", "nt"),
        patch("subprocess.run", side_effect=_fake_run),
        patch.dict("sys.modules", {"psutil": None}),
    ):
        mobile_connect._get_tailscale_ips()

    assert captured["cmd"] == ["tailscale", "ip", "-4"]
    assert captured["stdin"] == subprocess.DEVNULL
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        assert captured["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert captured["startupinfo"].wShowWindow == subprocess.SW_HIDE


def test_storage_pg_dump_source_hides_windows_console():
    src = (ROOT / "app" / "infra" / "storage.py").read_text(encoding="utf-8")
    assert '"stdin": subprocess.DEVNULL' in src
    assert "STARTF_USESHOWWINDOW" in src
    assert "SW_HIDE" in src


def test_desktop_splash_is_modern_and_skips_duplicate_bootstrap():
    src = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert 'bg_color = "#0F172A"' in src
    assert "DwmSetWindowAttribute" in src
    assert "skip_bootstrap" in src
    assert 'kwargs={"skip_bootstrap": True}' in src
    assert "Données locales :" not in src
