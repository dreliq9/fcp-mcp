import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver.exceptions import ToolError

import fcp_mcp.automation.osascript as automation
from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import FCPMCPError
from fcp_mcp.result_models.common import LegacyTextResult, ToolOutcome
from fcp_mcp.security.paths import PathPolicy
from fcp_mcp.utils.apps import InstalledApp
from fcp_mcp.version import distribution_version, package_version

_FCP_EDITION = InstalledApp(
    path=Path("/Applications/Final Cut Pro.app"),
    bundle_id="com.apple.FinalCut",
    executable="Final Cut Pro",
    version="12.2",
)

HOSTILE = 'x" & do shell script "touch /tmp/pwned" & "'


def test_project_query_serializes_apple_time_record_as_fcpxml_rational():
    source = automation.FCP_PROJECTS.source

    assert "sequence.duration().toString()" not in source
    assert 'duration.value + "/" + duration.timescale + "s"' in source


def test_direct_server_startup_rejects_before_runtime_construction():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
import sysconfig

sysconfig.get_config_vars()

from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.mcp_boundary import FCPFastMCP
from fcp_mcp.registry import PromptRegistry, ToolRegistry
from fcp_mcp.security.paths import PathPolicy
import fcp_mcp.mcp_boundary as mcp_boundary


def forbidden(*args, **kwargs):
    raise AssertionError("unsupported startup crossed a runtime boundary")


RuntimeConfig.from_env = classmethod(forbidden)
PathPolicy.__init__ = forbidden
ToolRegistry.__init__ = forbidden
PromptRegistry.__init__ = forbidden
mcp_boundary.build_mcp_server = forbidden
FCPFastMCP.run = forbidden

sys.platform = "linux"
import fcp_mcp.server as server

try:
    server.main()
except FCPMCPError as error:
    assert error.code is ErrorCode.UNSUPPORTED_PLATFORM
    assert str(error) == "unsupported_platform: fcp-mcp requires macOS"
else:
    raise AssertionError("direct startup accepted an unsupported platform")
""",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_lazy_server_access_rejects_before_runtime_construction():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
import sysconfig

sysconfig.get_config_vars()

from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.mcp_boundary import FCPFastMCP
from fcp_mcp.registry import PromptRegistry, ToolRegistry
from fcp_mcp.security.paths import PathPolicy
import fcp_mcp.mcp_boundary as mcp_boundary


def forbidden(*args, **kwargs):
    raise AssertionError("unsupported access crossed a runtime boundary")


RuntimeConfig.from_env = classmethod(forbidden)
PathPolicy.__init__ = forbidden
ToolRegistry.__init__ = forbidden
PromptRegistry.__init__ = forbidden
mcp_boundary.build_mcp_server = forbidden
FCPFastMCP.run = forbidden

sys.platform = "linux"
import fcp_mcp.server as server

dir(server)

try:
    from fcp_mcp.server import mcp
except FCPMCPError as error:
    assert error.code is ErrorCode.UNSUPPORTED_PLATFORM
    assert str(error) == "unsupported_platform: fcp-mcp requires macOS"
else:
    raise AssertionError("lazy access exposed mcp off macOS")

try:
    from fcp_mcp.server import fcpxml_validate
except FCPMCPError as error:
    assert error.code is ErrorCode.UNSUPPORTED_PLATFORM
    assert str(error) == "unsupported_platform: fcp-mcp requires macOS"
else:
    raise AssertionError("lazy access exposed fcpxml_validate off macOS")
""",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_private_helper_override_reaches_runtime_handler(
    monkeypatch,
    sample_fcpxml_path: Path,
):
    def redirected_input(*_args, **_kwargs):
        return sample_fcpxml_path

    monkeypatch.setattr(server, "_resolve_input", redirected_input)

    result = server.fcpxml_parse("redirected.fcpxml")

    assert result.structured.version == "1.11"
    assert [project.name for project in result.structured.projects] == [
        "Travel Vlog v1"
    ]


def test_patch_object_restores_runtime_owned_attributes_after_teardown(
    monkeypatch,
    sample_fcpxml_path: Path,
    tmp_path: Path,
):
    base_config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": os.pathsep.join(
                [str(sample_fcpxml_path.parent), str(tmp_path)]
            ),
        },
        home=tmp_path,
    )
    base_paths = PathPolicy(base_config)
    temporary_config = RuntimeConfig.from_env(
        {"FCP_MCP_OUTPUT_DIR": str(tmp_path)},
        home=tmp_path,
    )
    temporary_paths = PathPolicy(temporary_config)
    monkeypatch.setattr(server, "CONFIG", base_config)
    monkeypatch.setattr(server, "PATHS", base_paths)

    runtime = server._load_runtime()
    original_resolve_input = runtime._resolve_input

    def redirected_input(*_args, **_kwargs):
        return sample_fcpxml_path

    with (
        patch.object(server, "_resolve_input", redirected_input),
        patch.object(server, "CONFIG", temporary_config),
        patch.object(server, "PATHS", temporary_paths),
    ):
        assert runtime._resolve_input is redirected_input
        assert runtime.CONFIG is temporary_config
        assert runtime.PATHS is temporary_paths

    assert runtime._resolve_input is original_resolve_input
    assert runtime.CONFIG is base_config
    assert runtime.PATHS is base_paths

    result = server.fcpxml_parse(str(sample_fcpxml_path))
    assert result.structured.version == "1.11"
    assert [project.name for project in result.structured.projects] == [
        "Travel Vlog v1"
    ]


@pytest.fixture
def scoped_server_paths(
    monkeypatch,
    sample_fcpxml_path: Path,
    tmp_path: Path,
):
    config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": os.pathsep.join(
                [str(sample_fcpxml_path.parent), str(tmp_path)]
            ),
        },
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config), raising=False)
    return config


@pytest.fixture
def automation_calls(monkeypatch, tmp_path: Path):
    config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ENABLE_LIVE_CONTROL": "1",
        },
        home=tmp_path,
    )
    calls = []

    def fake(program, args=(), **kwargs):
        calls.append((program, tuple(args), kwargs))
        if program in {automation.FCP_EVENTS, automation.FCP_PROJECTS}:
            return "[]"
        return "ok"

    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(automation, "run_osascript", fake)
    return calls


@pytest.mark.parametrize(
    ("handler", "value", "expected_text"),
    [
        (server.fcp_get_events, HOSTILE, "[]"),
        (server.fcp_get_projects, HOSTILE, "[]"),
        (server.fcp_navigate, HOSTILE, "ok"),
        (server.fcp_menu_command, f"File > {HOSTILE}", "ok"),
        (server.fcp_share, HOSTILE, "ok"),
    ],
)
def test_live_handler_keeps_hostile_value_out_of_program_source(
    handler,
    value,
    expected_text,
    automation_calls,
):
    assert handler(value) == expected_text
    program, args, _ = automation_calls[-1]
    assert HOSTILE not in program.source
    assert HOSTILE in " ".join(args)


def test_keyboard_shortcut_passes_only_canonical_tokens(automation_calls):
    assert server.fcp_keyboard_shortcut("cmd+shift+e") == "ok"
    program, args, _ = automation_calls[-1]
    assert "cmd+shift+e" not in program.source
    assert args == ("cmd+shift+e", "e", "command", "shift")


def test_hostile_keyboard_shortcut_runs_nothing(automation_calls):
    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        server.fcp_keyboard_shortcut("cmd+'")
    assert automation_calls == []


def test_disabled_open_library_runs_no_external_command(monkeypatch, tmp_path: Path):
    config = RuntimeConfig.from_env(
        {"FCP_MCP_OUTPUT_DIR": str(tmp_path)},
        home=tmp_path,
    )
    called = False

    def runner(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server.subprocess, "run", runner)

    with pytest.raises(FCPMCPError, match="live_control_disabled"):
        server.fcp_open_library(str(tmp_path / "Library.fcpbundle"))
    assert called is False


def test_add_marker_success_text_stays_compatible(
    sample_fcpxml_path: Path,
    tmp_path: Path,
    scoped_server_paths,
):
    output = tmp_path / "marked.fcpxml"
    result = server.fcpxml_add_marker(
        str(sample_fcpxml_path),
        "Interview_A",
        "0s",
        "Marker",
        output_path=str(output),
    )

    assert result.text == f"Marker added. Saved to: {output}"


def test_tool_outcome_equality_preserves_structured_payload_identity():
    left = ToolOutcome(
        text="same text",
        structured=LegacyTextResult(result="left"),
    )
    right = ToolOutcome(
        text="same text",
        structured=LegacyTextResult(result="right"),
    )

    assert str(left) == "same text"
    assert left != "same text"
    assert "same text" != left
    assert left != right


def test_handler_rejects_same_file_output(
    sample_fcpxml_path: Path,
    tmp_path: Path,
    scoped_server_paths,
):
    source = tmp_path / "same-file.fcpxml"
    source.write_bytes(sample_fcpxml_path.read_bytes())

    with pytest.raises(FCPMCPError, match="same_file_forbidden"):
        server.fcpxml_add_marker(
            str(source),
            "Interview_A",
            "0s",
            "Marker",
            output_path=str(source),
        )


def test_generator_rejects_embedded_media_outside_read_roots(
    tmp_path: Path,
    scoped_server_paths,
):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.mov"
    outside.write_bytes(b"media")
    try:
        clips = json.dumps(
            [{"src": str(outside), "duration": "1s"}]
        )
        output = tmp_path / "timeline.fcpxml"

        with pytest.raises(FCPMCPError, match="path_outside_scope"):
            server.fcpxml_create_timeline(
                clips,
                output_path=str(output),
            )

        assert output.exists() is False
    finally:
        outside.unlink(missing_ok=True)


def test_create_timeline_accepts_explicit_asset_duration(
    tmp_path: Path,
    scoped_server_paths,
):
    media = tmp_path / "source.mov"
    media.write_bytes(b"media")
    output = tmp_path / "timeline.fcpxml"

    server.fcpxml_create_timeline(
        json.dumps(
            [
                {
                    "src": str(media),
                    "start": "900900/30000s",
                    "duration": "150150/30000s",
                    "asset_duration": "5735730/30000s",
                }
            ]
        ),
        output_path=str(output),
    )

    root = ET.parse(output).getroot()
    asset = root.find("./resources/asset")
    assert asset is not None
    assert asset.get("duration") == "5735730/30000s"


def test_create_timeline_rejects_short_explicit_asset_duration(
    tmp_path: Path,
    scoped_server_paths,
):
    media = tmp_path / "source.mov"
    media.write_bytes(b"media")
    output = tmp_path / "timeline.fcpxml"

    with pytest.raises(
        FCPMCPError,
        match="invalid_arguments: asset_duration.*must cover selected source range",
    ):
        server.fcpxml_create_timeline(
            json.dumps(
                [
                    {
                        "src": str(media),
                        "start": "10s",
                        "duration": "2s",
                        "asset_duration": "11s",
                    }
                ]
            ),
            output_path=str(output),
        )

    assert output.exists() is False


def test_puppet_rig_rejects_embedded_image_outside_read_roots(
    tmp_path: Path,
    scoped_server_paths,
):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.png"
    outside.write_bytes(b"image")
    try:
        rig = json.dumps(
            {
                "name": "unsafe",
                "parts": [
                    {
                        "name": "head",
                        "image": str(outside),
                    }
                ],
            }
        )

        with pytest.raises(FCPMCPError, match="path_outside_scope"):
            server.puppet_create_rig(rig)
    finally:
        outside.unlink(missing_ok=True)


def test_media_link_check_rejects_embedded_paths_outside_read_roots(
    sample_fcpxml_path: Path,
    scoped_server_paths,
):
    with pytest.raises(FCPMCPError, match="path_outside_scope"):
        server.fcpxml_check_media_links(str(sample_fcpxml_path))


@pytest.mark.parametrize(
    ("handler", "filename", "content_marker"),
    [
        (server.fcpxml_export_fcp7, "timeline.xml", "<xmeml"),
        (server.fcpxml_export_edl, "timeline.edl", "TITLE:"),
    ],
)
def test_generic_exports_atomically_backup_existing_destination(
    handler,
    filename,
    content_marker,
    sample_fcpxml_path: Path,
    tmp_path: Path,
    scoped_server_paths,
):
    output = tmp_path / filename
    output.write_text("BEFORE", encoding="utf-8")

    handler(str(sample_fcpxml_path), output_path=str(output))

    assert content_marker in output.read_text(encoding="utf-8")
    backups = list(tmp_path.glob(f"{filename}.bak.*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "BEFORE"


def test_missing_clip_is_a_domain_error(
    sample_fcpxml_path: Path,
    scoped_server_paths,
):
    with pytest.raises(FCPMCPError, match="target_not_found"):
        server.fcpxml_add_marker(
            str(sample_fcpxml_path),
            "missing",
            "0s",
            "Marker",
        )


def test_apply_template_fails_honestly(
    sample_fcpxml_path: Path,
    tmp_path: Path,
    scoped_server_paths,
):
    with pytest.raises(FCPMCPError, match="unsupported_contract"):
        server.fcpxml_apply_template(
            str(sample_fcpxml_path),
            '[{"src":"replacement.mov","duration":"1s"}]',
            output_path=str(tmp_path / "unused.fcpxml"),
        )


@pytest.mark.asyncio
async def test_missing_clip_is_wire_error(tmp_path: Path, sample_fcpxml_path: Path):
    source = tmp_path / "source.fcpxml"
    source.write_bytes(sample_fcpxml_path.read_bytes())
    environment = os.environ.copy()
    environment.update(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": str(tmp_path),
            "FCP_MCP_PROFILE": "full",
        }
    )
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fcp_mcp"],
        env=environment,
    )

    async with Client(
        stdio_client(parameters),
        mode="auto",
        raise_exceptions=True,
    ) as client:
        result = await client.call_tool(
            "fcpxml_add_marker",
            {
                "path": str(source),
                "clip_name": "missing",
                "start": "0s",
                "value": "Marker",
            },
        )

    assert result.is_error is True
    assert "target_not_found" in result.content[0].text
    assert (tmp_path / "source_modified.fcpxml").exists() is False


def test_malformed_json_is_invalid_arguments(
    sample_fcpxml_path: Path,
    scoped_server_paths,
):
    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        server.fcpxml_batch_add_markers(
            str(sample_fcpxml_path),
            "{",
        )


def test_invalid_speed_is_invalid_arguments(
    sample_fcpxml_path: Path,
    scoped_server_paths,
):
    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        server.fcpxml_change_speed(
            str(sample_fcpxml_path),
            "Interview_A",
            0,
        )


def test_empty_srt_is_invalid_arguments(
    sample_fcpxml_path: Path,
    tmp_path: Path,
    scoped_server_paths,
):
    srt = tmp_path / "empty.srt"
    srt.write_text("", encoding="utf-8")

    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        server.fcpxml_import_srt(
            str(sample_fcpxml_path),
            str(srt),
        )


def test_unknown_puppet_preset_is_invalid_arguments(
    tmp_path: Path,
    scoped_server_paths,
):
    image = tmp_path / "head.png"
    image.write_bytes(b"image")
    rig = json.dumps(
        {
            "name": "puppet",
            "parts": [{"name": "head", "image": str(image)}],
        }
    )

    with pytest.raises(FCPMCPError, match="invalid_arguments"):
        server.puppet_preset_motion(rig, preset="teleport")


def test_fcp_running_probe_failure_is_a_command_error(monkeypatch):
    def time_out(*_args, **_kwargs):
        raise TimeoutError("probe stalled")

    monkeypatch.setattr(server.subprocess, "run", time_out)
    monkeypatch.setattr(automation, "find_final_cut_pro", lambda: _FCP_EDITION)

    with pytest.raises(FCPMCPError, match="command_failed"):
        server.fcp_is_running()


@pytest.mark.asyncio
async def test_tool_boundary_sanitizes_unexpected_failures(caplog):
    boundary = server.FCPFastMCP("boundary-test")

    @boundary.tool()
    def explode() -> str:
        raise RuntimeError("private implementation detail")

    with pytest.raises(ToolError) as caught:
        await boundary.call_tool("explode", {})

    assert "internal_error: Unexpected internal failure" in str(caught.value)
    assert "private implementation detail" not in str(caught.value)
    assert "private implementation detail" in caplog.text


@pytest.mark.asyncio
async def test_tool_boundary_preserves_coded_domain_failures():
    boundary = server.FCPFastMCP("boundary-test")

    @boundary.tool()
    def missing() -> str:
        raise FCPMCPError(
            server.ErrorCode.TARGET_NOT_FOUND,
            "clip missing",
        )

    with pytest.raises(ToolError, match="target_not_found"):
        await boundary.call_tool("missing", {})


@pytest.mark.asyncio
async def test_tool_boundary_codes_schema_validation_as_invalid_arguments():
    boundary = server.FCPFastMCP("boundary-test")

    @boundary.tool()
    def requires_count(count: int) -> str:
        return str(count)

    with pytest.raises(ToolError, match="invalid_arguments"):
        await boundary.call_tool("requires_count", {"count": "not-an-integer"})


def test_fcp_running_probe_success_remains_json(monkeypatch):
    monkeypatch.setattr(automation, "find_final_cut_pro", lambda: _FCP_EDITION)
    monkeypatch.setattr(
        server.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout="true\n",
            stderr="",
        ),
    )

    assert json.loads(server.fcp_is_running()) == {"running": True}


def test_puppet_animation_success_stays_compatible(
    tmp_path: Path,
    scoped_server_paths,
):
    image = tmp_path / "head.png"
    image.write_bytes(b"image")
    rig = json.dumps(
        {
            "name": "puppet",
            "parts": [{"name": "head", "image": str(image)}],
        }
    )
    animations = json.dumps(
        [
            {
                "part": "head",
                "property": "rotation",
                "keyframes": [
                    {"time": "0s", "value": 0},
                    {"time": "1s", "value": 10},
                ],
            }
        ]
    )
    output = tmp_path / "animated.fcpxml"

    result = json.loads(
        server.puppet_animate(
            rig,
            animations,
            duration="2s",
            output_path=str(output),
        )
    )

    assert result["status"] == "animated_scene_built"
    assert result["animations"] == 1
    assert output.is_file()


@pytest.mark.asyncio
async def test_missing_media_is_wire_error_and_creates_no_output(tmp_path: Path):
    output = tmp_path / "thumbnail.jpg"
    environment = os.environ.copy()
    environment.update(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": str(tmp_path),
            "FCP_MCP_PROFILE": "full",
        }
    )
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fcp_mcp"],
        env=environment,
    )

    async with Client(
        stdio_client(parameters),
        mode="auto",
        raise_exceptions=True,
    ) as client:
        result = await client.call_tool(
            "media_extract_thumbnail",
            {
                "path": str(tmp_path / "missing.mov"),
                "output_path": str(output),
            },
        )

    assert result.is_error is True
    assert output.exists() is False


@pytest.mark.asyncio
async def test_wire_identity_and_doctor_versions_are_truthful(tmp_path: Path):
    environment = os.environ.copy()
    environment["FCP_MCP_OUTPUT_DIR"] = str(tmp_path)
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fcp_mcp"],
        env=environment,
    )

    async with Client(
        stdio_client(parameters),
        mode="auto",
        raise_exceptions=True,
    ) as client:
        result = await client.call_tool("fcp_doctor")
        server_info = client.server_info

    assert server_info.name == "fcp-mcp"
    assert server_info.version == package_version()
    assert result.is_error is False
    assert result.structured_content["package_version"] == "0.3.0"
    assert result.structured_content["mcp_sdk_version"] == distribution_version("mcp")
    assert result.structured_content["wire_server_version"] == package_version()


def test_monkeypatch_undo_restores_runtime_owned_attributes_through_facade():
    """pytest >= 9.2 restores via the facade's own __dict__ unless a data
    descriptor owns the name; undo must never erase the runtime attribute."""
    runtime = server._load_runtime()
    original_config = runtime.CONFIG
    original_paths = runtime.PATHS
    sentinel = object()

    for _ in range(2):
        with pytest.MonkeyPatch.context() as patcher:
            patcher.setattr(server, "CONFIG", sentinel)
            patcher.setattr(server, "PATHS", sentinel)
            assert runtime.CONFIG is sentinel
            assert server.PATHS is sentinel
        assert runtime.CONFIG is original_config
        assert runtime.PATHS is original_paths
        assert server.PATHS is original_paths
