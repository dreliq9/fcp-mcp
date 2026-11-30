from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from fcp_mcp.automation import osascript as automation_module
from fcp_mcp.automation.osascript import OsaProgram, parse_shortcut, run_osascript
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.utils.apps import InstalledApp

HOSTILE = 'x" & do shell script "touch /tmp/pwned" & "'


def config(tmp_path: Path, enabled: bool) -> RuntimeConfig:
    return RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ENABLE_LIVE_CONTROL": "1" if enabled else "0",
        },
        home=tmp_path,
    )


def test_dynamic_value_is_argv_not_script_source(tmp_path: Path):
    captured = {}

    def runner(command, **kwargs):
        captured["command"] = command
        return CompletedProcess(command, 0, "ok\n", "")

    program = OsaProgram(
        language="AppleScript",
        source="on run argv\nreturn item 1 of argv\nend run",
    )
    assert run_osascript(
        program,
        [HOSTILE],
        config=config(tmp_path, True),
        runner=runner,
    ) == "ok"
    source_index = captured["command"].index("-e") + 1
    assert HOSTILE not in captured["command"][source_index]
    assert captured["command"][-1] == HOSTILE


def test_live_control_disabled_runs_nothing(tmp_path: Path):
    called = False

    def runner(command, **kwargs):
        nonlocal called
        called = True
        return CompletedProcess(command, 0, "", "")

    with pytest.raises(FCPMCPError, match="live_control_disabled"):
        run_osascript(
            OsaProgram("AppleScript", "return true"),
            config=config(tmp_path, False),
            runner=runner,
        )
    assert called is False


def test_nonzero_osascript_is_command_failure(tmp_path: Path):
    def runner(command, **kwargs):
        return CompletedProcess(command, 1, "", "Execution failed")

    with pytest.raises(FCPMCPError, match="command_failed"):
        run_osascript(
            OsaProgram("AppleScript", "return true"),
            config=config(tmp_path, True),
            runner=runner,
        )


def test_accessibility_denial_is_permission_failure(tmp_path: Path):
    def runner(command, **kwargs):
        return CompletedProcess(command, 1, "", "Not authorized to send Apple events")

    with pytest.raises(FCPMCPError, match="permission_denied"):
        run_osascript(
            OsaProgram("AppleScript", "return true"),
            config=config(tmp_path, True),
            runner=runner,
        )


def test_timeout_is_command_failure(tmp_path: Path):
    def runner(command, **kwargs):
        raise TimeoutExpired(command, kwargs["timeout"])

    with pytest.raises(FCPMCPError, match="command_failed"):
        run_osascript(
            OsaProgram("JavaScript", "function run(argv) { return argv[0]; }"),
            ["value"],
            timeout=0.01,
            config=config(tmp_path, True),
            runner=runner,
        )


def test_missing_osascript_is_dependency_failure(tmp_path: Path):
    def runner(command, **kwargs):
        raise FileNotFoundError("osascript")

    with pytest.raises(FCPMCPError, match="dependency_missing"):
        run_osascript(
            OsaProgram("AppleScript", "return true"),
            config=config(tmp_path, True),
            runner=runner,
        )


def test_launch_permission_error_is_permission_failure(tmp_path: Path):
    def runner(command, **kwargs):
        raise PermissionError("denied")

    with pytest.raises(FCPMCPError, match="permission_denied"):
        run_osascript(
            OsaProgram("AppleScript", "return true"),
            config=config(tmp_path, True),
            runner=runner,
        )


def test_other_launch_error_is_command_failure(tmp_path: Path):
    def runner(command, **kwargs):
        raise OSError("launch failed")

    with pytest.raises(FCPMCPError, match="command_failed"):
        run_osascript(
            OsaProgram("AppleScript", "return true"),
            config=config(tmp_path, True),
            runner=runner,
        )


def test_unsupported_osa_language_is_rejected():
    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        OsaProgram("Ruby", "return true")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cmd+shift+e", ("e", ("command", "shift"))),
        ("control+left", ("left", ("control",))),
        ("alt+space", ("space", ("option",))),
    ],
)
def test_shortcut_parser_returns_canonical_tokens(raw, expected):
    assert parse_shortcut(raw) == expected


@pytest.mark.parametrize("raw", ["", "cmd", "cmd+shift+e+x", "cmd+'", "bogus+e"])
def test_invalid_shortcuts_are_rejected(raw):
    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        parse_shortcut(raw)


# --- Final Cut discovery and permission reporting ---------------------------


FCP_EDITION = InstalledApp(
    path=Path("/Applications/Final Cut Pro Creator Studio.app"),
    bundle_id="com.apple.FinalCutApp",
    executable="Final Cut Pro",
    version="13.0",
)
TARGETED = OsaProgram("JavaScript", "function run(argv) { return argv[0]; }", targets_final_cut=True)
UI = OsaProgram(
    "AppleScript", "on run argv\nend run", targets_final_cut=True, ui_scripting=True
)


def test_final_cut_programs_receive_discovered_bundle_id_first(tmp_path, monkeypatch):
    monkeypatch.setattr(automation_module, "find_final_cut_pro", lambda: FCP_EDITION)
    captured = {}

    def runner(command, **kwargs):
        captured["command"] = command
        return CompletedProcess(command, 0, "ok", "")

    run_osascript(TARGETED, ["user-arg"], config=config(tmp_path, True), runner=runner)

    assert captured["command"][-2:] == ["com.apple.FinalCutApp", "user-arg"]


def test_every_final_cut_program_is_addressed_by_bundle_id():
    programs = [
        value for value in vars(automation_module).values() if isinstance(value, OsaProgram)
    ]
    assert programs
    for program in programs:
        assert program.targets_final_cut, program
        assert 'Application("Final Cut Pro")' not in program.source
        assert 'application "Final Cut Pro"' not in program.source
        assert 'process "Final Cut Pro"' not in program.source


def test_missing_final_cut_is_reported_before_running(tmp_path, monkeypatch):
    monkeypatch.setattr(automation_module, "find_final_cut_pro", lambda: None)

    def runner(*_args, **_kwargs):
        raise AssertionError("osascript must not run")

    with pytest.raises(FCPMCPError) as caught:
        run_osascript(TARGETED, config=config(tmp_path, True), runner=runner)
    assert caught.value.code is ErrorCode.DEPENDENCY_MISSING


@pytest.mark.parametrize(
    ("stderr", "permission"),
    [
        ("execution error: Not authorized to send Apple events to Final Cut Pro. (-1743)",
         "automation"),
        ("System Events got an error: osascript is not allowed assistive access. (-25211)",
         "accessibility"),
        (
            (
                "306:336: execution error: System Events obteve um erro: osascript não tem "
                "permissão para acionar teclas. (1002)"
            ),
            "accessibility",
        ),
    ],
)
def test_permission_failures_name_the_permission(tmp_path, monkeypatch, stderr, permission):
    monkeypatch.setattr(automation_module, "find_final_cut_pro", lambda: FCP_EDITION)

    def runner(command, **_kwargs):
        return CompletedProcess(command, 1, "", stderr)

    with pytest.raises(FCPMCPError) as caught:
        run_osascript(UI, config=config(tmp_path, True), runner=runner)
    assert caught.value.code is ErrorCode.PERMISSION_DENIED
    assert caught.value.details["permission"] == permission
    assert "Privacy & Security" in caught.value.message


def test_timeout_names_the_permissions_that_may_be_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(automation_module, "find_final_cut_pro", lambda: FCP_EDITION)

    def runner(command, **kwargs):
        raise TimeoutExpired(command, kwargs["timeout"])

    with pytest.raises(FCPMCPError) as caught:
        run_osascript(UI, timeout=3, config=config(tmp_path, True), runner=runner)
    assert caught.value.code is ErrorCode.COMMAND_FAILED
    assert caught.value.details["possible_permissions"] == ["automation", "accessibility"]
    assert "automation and accessibility" in caught.value.message


def test_invalid_index_is_not_reported_as_a_permission(tmp_path, monkeypatch):
    monkeypatch.setattr(automation_module, "find_final_cut_pro", lambda: FCP_EDITION)

    def runner(command, **_kwargs):
        return CompletedProcess(
            command, 1, "", "System Events got an error: Can't get menu item 1. Invalid index. (-1719)"
        )

    with pytest.raises(FCPMCPError) as caught:
        run_osascript(UI, config=config(tmp_path, True), runner=runner)
    assert caught.value.code is ErrorCode.COMMAND_FAILED
