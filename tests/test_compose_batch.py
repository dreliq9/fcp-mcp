"""fcpxml_compose_batch: one in-memory document, one commit."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcpxml import compose_ops
from fcp_mcp.fcpxml.validator import FCPXMLValidator
from fcp_mcp.security.paths import PathPolicy
from scripts.apple_dtd_gate import validate_fcpxml

FIXTURE = Path(__file__).parent / "fixtures" / "vertical_composition.fcpxml"
GENERATOR_UID = ".../Generators.localized/Solids.localized/Custom.localized/Custom.motn"
EFFECT_UID = "~/Effects.localized/Example/Look/Look.moef"
TRANSITION_UID = "~/Transitions.localized/Example/Swipe/Swipe.motr"


def _dtd_dirs() -> list[Path]:
    return sorted(
        Path("/Applications").glob(
            "Final Cut Pro*.app/Contents/Frameworks/Interchange.framework/Versions/A/Resources"
        )
    )


def _assert_valid(path: Path) -> None:
    assert FCPXMLValidator().validate_file(path).valid
    for resources in _dtd_dirs():
        validate_fcpxml(path, dtd_path=resources / "FCPXMLv1_11.dtd")


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": str(tmp_path),
            "FCP_MCP_PROFILE": "full",
        },
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))
    path = tmp_path / "vertical.fcpxml"
    shutil.copy2(FIXTURE, path)
    return path


ALL_KINDS = [
    {"op": "set_clip_transform", "clip_name": "Talk", "position_y": -25, "scale_x": 1.5,
     "scale_y": 1.5},
    {"op": "add_connected_generator", "generator_name": "Backdrop",
     "generator_uid": GENERATOR_UID, "timeline_offset": "3600s", "duration": "10s",
     "lane": -1},
    {"op": "add_connected_title", "text": "Hook", "timeline_offset": "3601s",
     "duration": "2s", "lane": 2, "position_y": 25,
     "params_json": {"9999/1/2": {"name": "Size", "value": "90"}}},
    {"op": "add_video_effect", "clip_name": "Hook", "effect_name": "Look",
     "effect_uid": EFFECT_UID},
    {"op": "add_video_effect", "clip_name": "Talk", "effect_name": "Look",
     "effect_uid": EFFECT_UID, "occurrence": 2},
    {"op": "add_transform_keyframes", "clip_name": "Hook", "param": "scale",
     "keyframes_json": [{"time": "0s", "value": "0 0"},
                        {"time": "1/2s", "value": "1 1", "interp": "ease"}]},
    {"op": "add_transition_template", "after_clip_name": "Talk", "effect_name": "Swipe",
     "effect_uid": TRANSITION_UID, "duration": "1s"},
]


def _single_tool_calls(source: Path, tmp_path: Path) -> Path:
    """The same operations as ALL_KINDS, through the single tools."""
    steps = [tmp_path / f"single{n}.fcpxml" for n in range(len(ALL_KINDS))]
    server.fcpxml_set_clip_transform(
        str(source), "Talk", position_y=-25, scale_x=1.5, scale_y=1.5, output_path=str(steps[0])
    )
    server.fcpxml_add_connected_generator(
        str(steps[0]), "Backdrop", GENERATOR_UID, "3600s", "10s", lane=-1,
        output_path=str(steps[1]),
    )
    server.fcpxml_add_connected_title(
        str(steps[1]), "Hook", "3601s", "2s", lane=2, position_y=25,
        params_json='{"9999/1/2": {"name": "Size", "value": "90"}}', output_path=str(steps[2]),
    )
    server.fcpxml_add_video_effect(
        str(steps[2]), "Hook", "Look", EFFECT_UID, output_path=str(steps[3])
    )
    server.fcpxml_add_video_effect(
        str(steps[3]), "Talk", "Look", EFFECT_UID, occurrence=2, output_path=str(steps[4])
    )
    server.fcpxml_add_transform_keyframes(
        str(steps[4]), "Hook", "scale",
        '[{"time": "0s", "value": "0 0"}, {"time": "1/2s", "value": "1 1", "interp": "ease"}]',
        output_path=str(steps[5]),
    )
    server.fcpxml_add_transition_template(
        str(steps[5]), "Talk", "Swipe", TRANSITION_UID, "1s", output_path=str(steps[6])
    )
    return steps[-1]


def test_batch_applies_every_kind_once_and_matches_single_tools(source, tmp_path):
    out = tmp_path / "batch.fcpxml"
    original = source.read_bytes()

    outcome = server.fcpxml_compose_batch(str(source), json.dumps(ALL_KINDS), str(out))

    assert source.read_bytes() == original
    result = outcome.structured
    assert (result.operation_count, result.applied_count, result.failed_count) == (7, 7, 0)
    assert result.op_counts == {
        "set_clip_transform": 1, "add_connected_generator": 1, "add_connected_title": 1,
        "add_video_effect": 2, "add_transform_keyframes": 1, "add_transition_template": 1,
    }
    # generator, title, the effect (reused on the 2nd use) and the transition effect
    assert result.resources_created == 4
    assert [r.resource_created for r in result.operations if r.op == "add_video_effect"] == [
        True, False,
    ]
    assert [r.element_type for r in result.operations] == [
        "adjust-transform", "video", "title", "filter-video", "filter-video",
        "keyframeAnimation", "transition",
    ]
    assert result.receipt.disposition == "committed"
    assert outcome.text == f"7/7 operations applied. Saved to: {out.resolve()}"
    _assert_valid(out)

    singles = _single_tool_calls(source, tmp_path)
    assert ElementTree.canonicalize(from_file=str(out)) == ElementTree.canonicalize(
        from_file=str(singles)
    )


def test_later_operations_see_earlier_results(source, tmp_path):
    out = tmp_path / "ordered.fcpxml"
    operations = [
        {"op": "add_connected_title", "text": "Caption", "timeline_offset": "3601s",
         "duration": "1s"},
        {"op": "add_video_effect", "clip_name": "Caption", "effect_name": "Look",
         "effect_uid": EFFECT_UID},
    ]
    server.fcpxml_compose_batch(str(source), json.dumps(operations), str(out))

    title = ElementTree.parse(out).getroot().find(".//spine/asset-clip/title")
    assert title.get("name") == "Caption"
    assert title.find("filter-video") is not None


@pytest.mark.parametrize(
    ("operations", "index", "code"),
    [
        # apply-time failure at index 2: unknown clip
        (ALL_KINDS[:2] + [{"op": "add_video_effect", "clip_name": "Nope", "effect_name": "X",
                           "effect_uid": EFFECT_UID}], 2, ErrorCode.TARGET_NOT_FOUND),
        # parse-time failure at index 1: bad time
        ([ALL_KINDS[0], {"op": "add_connected_title", "text": "x", "timeline_offset": "1.5s",
                         "duration": "1s"}], 1, ErrorCode.INVALID_ARGUMENTS),
        # unknown op / argument
        ([ALL_KINDS[0], {"op": "delete_everything"}], 1, ErrorCode.INVALID_ARGUMENTS),
        ([{"op": "set_clip_transform", "clip_name": "Talk", "colour": "red"}], 0,
         ErrorCode.INVALID_ARGUMENTS),
        ([{"op": "set_clip_transform"}], 0, ErrorCode.INVALID_ARGUMENTS),
        ([{"op": "set_clip_transform", "clip_name": "Talk", "position_x": "left"}], 0,
         ErrorCode.INVALID_ARGUMENTS),
        ([ALL_KINDS[0], "not an object"], 1, ErrorCode.INVALID_ARGUMENTS),
    ],
)
def test_failing_operation_aborts_the_whole_batch(source, tmp_path, operations, index, code):
    out = tmp_path / "never.fcpxml"
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_compose_batch(str(source), json.dumps(operations), str(out))
    assert caught.value.code is code
    assert caught.value.details["operation_index"] == index
    assert f"operation {index} (" in caught.value.message
    assert not out.exists()


def test_skip_mode_commits_the_rest_and_reports_failures(source, tmp_path):
    out = tmp_path / "skip.fcpxml"
    operations = [
        {"op": "add_connected_title", "text": "One", "timeline_offset": "3601s",
         "duration": "1s"},
        {"op": "add_connected_title", "text": "Late", "timeline_offset": "9999s",
         "duration": "1s"},
        {"op": "add_video_effect", "clip_name": "Missing", "effect_name": "Look",
         "effect_uid": EFFECT_UID},
        {"op": "add_connected_title", "text": "Two", "timeline_offset": "3615s",
         "duration": "1s"},
    ]
    outcome = server.fcpxml_compose_batch(
        str(source), json.dumps(operations), str(out), stop_on_error=False
    )

    result = outcome.structured
    assert (result.applied_count, result.failed_count) == (2, 2)
    assert [(f.index, f.code) for f in result.failures] == [
        (1, "target_not_found"), (2, "target_not_found"),
    ]
    root = ElementTree.parse(out).getroot()
    assert sorted(t.get("name") for t in root.iter("title")) == ["One", "Two"]
    # the failed effect op left no orphan resource behind
    assert all(e.get("uid") != EFFECT_UID for e in root.findall("resources/effect"))
    assert "(2 skipped)" in outcome.text
    _assert_valid(out)


def test_skip_mode_with_nothing_applicable_writes_nothing(source, tmp_path):
    out = tmp_path / "never.fcpxml"
    operations = [{"op": "set_clip_transform", "clip_name": "Nope"}]
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_compose_batch(
            str(source), json.dumps(operations), str(out), stop_on_error=False
        )
    assert caught.value.code is ErrorCode.OPERATION_FAILED
    assert not out.exists()


@pytest.mark.parametrize(
    "operations_json",
    ["[]", "{}", "not json", json.dumps([{"op": "set_clip_transform", "clip_name": "Talk"}] * 5001)],
)
def test_batch_shape_and_limits(source, tmp_path, operations_json):
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_compose_batch(str(source), operations_json, str(tmp_path / "n.fcpxml"))
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS


def test_batch_json_size_limit(monkeypatch, source, tmp_path):
    monkeypatch.setattr(compose_ops, "MAX_BATCH_JSON_BYTES", 64)
    operations = json.dumps([{"op": "set_clip_transform", "clip_name": "Talk"}] * 5)
    with pytest.raises(FCPMCPError, match="exceeds 64 bytes"):
        server.fcpxml_compose_batch(str(source), operations, str(tmp_path / "n.fcpxml"))


def test_stop_on_error_must_be_boolean(source, tmp_path):
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_compose_batch(str(source), json.dumps(ALL_KINDS[:1]), "", "yes")
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS


def test_same_file_output_is_still_refused(source):
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_compose_batch(str(source), json.dumps(ALL_KINDS[:1]), str(source))
    assert caught.value.code is ErrorCode.SAME_FILE_FORBIDDEN


def test_five_hundred_operations_commit_quickly_and_truncate_detail(source, tmp_path):
    operations: list[dict] = [ALL_KINDS[0], ALL_KINDS[1]]
    for index in range(350):
        frames = 30 + index  # one caption per frame across the first Talk clip
        operations.append({
            "op": "add_connected_title", "text": f"word {index}",
            "timeline_offset": f"{108000 + frames}/30s", "duration": "1/30s", "lane": 3,
            "position_y": 20,
        })
    for index in range(148):
        operations.append({
            "op": "add_video_effect", "clip_name": f"word {index}", "effect_name": "Look",
            "effect_uid": EFFECT_UID,
        })
    out = tmp_path / "big.fcpxml"

    started = time.perf_counter()
    outcome = server.fcpxml_compose_batch(str(source), json.dumps(operations), str(out))
    elapsed = time.perf_counter() - started

    result = outcome.structured
    assert result.applied_count == 500
    assert result.op_counts["add_connected_title"] == 350
    assert len(result.operations) == 100 and result.operations_truncated is True
    assert sum(1 for _ in ElementTree.parse(out).getroot().iter("title")) == 350
    assert elapsed < 30, f"500 operations took {elapsed:.2f}s"
    _assert_valid(out)


@pytest.mark.asyncio
async def test_wire_result_is_the_typed_batch_model(source, tmp_path):
    from fcp_mcp.result_models.fcpxml import ComposeBatchResult

    out = tmp_path / "wire.fcpxml"
    result = await server.mcp.call_tool(
        "fcpxml_compose_batch",
        {"path": str(source), "operations_json": json.dumps(ALL_KINDS), "output_path": str(out)},
    )
    assert result.is_error is False
    definitions = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert definitions["fcpxml_compose_batch"].output_schema["title"] == "ComposeBatchResult"
    model = ComposeBatchResult.model_validate(result.structured_content)
    assert model.applied_count == len(ALL_KINDS)
    assert ComposeBatchResult.model_config["frozen"] is True
