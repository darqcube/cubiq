"""mcp-check's boot-time heal unit check: a unit that cannot heal is said, never a failure of the check itself.

The incident it catches: the unit was installed from a checkout that later moved. At boot it failed before it ran
(no such working directory), so the next reboot left every MCP server without its published port."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("mcp_check", ROOT / "scripts" / "mcp-check.py")
mcp_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp_check)


def unit(root: Path, **changes: str) -> dict[str, str]:
    """A heal unit as systemd reports it, installed from `root` and working."""
    return {"LoadState": "loaded", "UnitFileState": "enabled", "WorkingDirectory": str(root),
            "Restart": "on-failure", **changes}


def test_a_working_unit_is_no_problem(tmp_path: Path) -> None:
    assert mcp_check.heal_unit_problem(unit(tmp_path), tmp_path) is None


def test_a_unit_from_a_moved_checkout_is_said_with_both_folders(tmp_path: Path) -> None:
    old = "/home/ops/OLD-CHECKOUT"
    problem = mcp_check.heal_unit_problem(unit(tmp_path, WorkingDirectory=old), tmp_path)
    assert old in problem and str(tmp_path) in problem and "fails at boot" in problem


def test_a_unit_that_cannot_heal_warns_and_never_fails_the_check(monkeypatch: pytest.MonkeyPatch,
                                                                    capsys: pytest.CaptureFixture) -> None:
    """The unit runs mcp-check itself, under Restart=on-failure: failing for the unit would retry for nothing."""
    monkeypatch.setattr(mcp_check, "check", lambda host, name, port, token: (True, "3 tools: a, b, c"))
    monkeypatch.setattr(mcp_check, "runs_the_servers", lambda: True)
    monkeypatch.setattr(mcp_check, "unit_properties", lambda name: unit(Path("/elsewhere")))
    monkeypatch.setattr("sys.argv", ["mcp-check.py", "--token", "t"])
    assert mcp_check.main() == 0
    assert "warn  darqcube-mcp-heal.service runs in /elsewhere" in capsys.readouterr().out
