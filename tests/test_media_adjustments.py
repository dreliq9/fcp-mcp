"""Connected media, volume, crop, blend, and effect-parameter keyframes."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcpxml import compose_ops
from fcp_mcp.fcpxml.validator import FCPXMLValidator
from fcp_mcp.media import ffprobe
from fcp_mcp.security.paths import PathPolicy
from scripts.apple_dtd_gate import validate_fcpxml

FIXTURE = Path(__file__).parent / "fixtures" / "vertical_composition.fcpxml"
EFFECT_UID = "~/Effects.localized/Example/Look/Look.moef"


def _ffmpeg() -> str | None:
    try:
        return ffprobe._find_ffmpeg()
    except FCPMCPError:
        return None


FFMPEG = _ffmpeg()
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg/ffprobe not installed")


def _run(*arguments: str) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *arguments],
                   check=True, timeout=60)


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, Path]:
    if FFMPEG is None:
        pytest.skip("ffmpeg/ffprobe not installed")
    folder = tmp_path_factory.mktemp("media")
    _run("-f", "lavfi", "-i", "color=c=orange:s=640x360", "-frames:v", "1",
         str(folder / "still.png"))
    _run("-f", "lavfi", "-i", "sine=frequency=880:duration=3:sample_rate=48000",
         "-c:a", "aac", str(folder / "sfx.m4a"))
    _run("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=4",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(folder / "broll.mov"))
    _run("-display_rotation", "90", "-i", str(folder / "broll.mov"), "-c", "copy",
         str(folder / "phone.mov"))
    return {"folder": folder, **{p.stem: p for p in folder.iterdir()}}


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request) -> Path:
    roots = str(tmp_path)
    if "media" in request.fixturenames:
        roots += f":{request.getfixturevalue('media')['folder']}"
    config = RuntimeConfig.from_env(
        {"FCP_MCP_OUTPUT_DIR": str(tmp_path), "FCP_MCP_ALLOWED_ROOTS": roots,
         "FCP_MCP_PROFILE": "full"},
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))
    path = tmp_path / "vertical.fcpxml"
    shutil.copy2(FIXTURE, path)
    return path


def _dtd_dirs() -> list[Path]:
    return sorted(Path("/Applications").glob(
        "Final Cut Pro*.app/Contents/Frameworks/Interchange.framework/Versions/A/Resources"
    ))


def _assert_valid(path: Path) -> None:
    assert FCPXMLValidator().validate_file(path).valid
    for resources in _dtd_dirs():
        for version in ("1_11", "1_15"):
            dtd = resources / f"FCPXMLv{version}.dtd"
            if dtd.is_file():
                candidate = path.with_name(f"{path.stem}-{version}.fcpxml")
                candidate.write_text(path.read_text(encoding="utf-8").replace(
                    'fcpxml version="1.11"', f'fcpxml version="{version.replace("_", ".")}"'
                ), encoding="utf-8")
                validate_fcpxml(candidate, dtd_path=dtd)


def _talk(path: Path) -> ElementTree.Element:
    return ElementTree.parse(path).getroot().find(".//spine/asset-clip")


# --- connected media ---------------------------------------------------------------


@needs_ffmpeg
def test_still_audio_and_video_media(media, source, tmp_path):
    steps = [tmp_path / f"m{n}.fcpxml" for n in range(4)]
    still = server.fcpxml_add_connected_clip(
        str(source), str(media["still"]), "3601s", "2s", lane=2, position_y=25,
        scale_x=0.5, scale_y=0.5, output_path=str(steps[0]),
    ).structured
    sfx = server.fcpxml_add_connected_clip(
        str(steps[0]), str(media["sfx"]), "3601s", "1s", lane=-1, role="effects",
        gain_db=-6, output_path=str(steps[1]),
    ).structured
    broll = server.fcpxml_add_connected_clip(
        str(steps[1]), str(media["broll"]), "3602s", "2s", source_start="1s",
        output_path=str(steps[2]),
    ).structured
    again = server.fcpxml_add_connected_clip(
        str(steps[2]), str(media["broll"]), "3613s", "1s", name="again",
        output_path=str(steps[3]),
    ).structured

    assert (still.element_type, still.is_still, still.offset) == ("video", True, "11s")
    assert (sfx.element_type, sfx.has_video, sfx.lane) == ("asset-clip", False, -1)
    assert broll.asset_created is True and again.asset_created is False
    assert again.asset_id == broll.asset_id and again.parent_name == "Talk"
    root = ElementTree.parse(steps[3]).getroot()
    assets = {a.get("name"): a for a in root.findall("resources/asset")}
    assert assets["still"].get("duration") == "0s"
    still_format = next(f for f in root.findall("resources/format")
                        if f.get("id") == assets["still"].get("format"))
    assert still_format.get("frameDuration") is None
    assert assets["sfx"].get("format") is None
    talk = _talk(steps[3])
    sfx_clip = talk.find("asset-clip[@name='sfx']")
    assert sfx_clip.get("audioRole") == "effects"
    assert sfx_clip.find("adjust-volume").get("amount") == "-6dB"
    assert talk.find("asset-clip[@name='broll']").get("start") == "1s"
    _assert_valid(steps[3])


@needs_ffmpeg
def test_rotated_media_gets_displayed_size(media, source, tmp_path):
    out = tmp_path / "phone.fcpxml"
    server.fcpxml_add_connected_clip(
        str(source), str(media["phone"]), "3601s", "1s", output_path=str(out)
    )
    root = ElementTree.parse(out).getroot()
    asset = next(a for a in root.findall("resources/asset") if a.get("name") == "phone")
    fmt = next(f for f in root.findall("resources/format") if f.get("id") == asset.get("format"))
    assert (fmt.get("width"), fmt.get("height")) == ("180", "320")


@needs_ffmpeg
def test_connected_media_errors(media, source, tmp_path):
    with pytest.raises(FCPMCPError, match="runs past the end"):
        server.fcpxml_add_connected_clip(
            str(source), str(media["broll"]), "3601s", "4s", source_start="1s",
            output_path=str(tmp_path / "n.fcpxml"),
        )
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_add_connected_clip(
            str(source), str(media["broll"]), "3601s", "1s", source_start="-1s",
            output_path=str(tmp_path / "n.fcpxml"),
        )
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS
    assert not (tmp_path / "n.fcpxml").exists()


@needs_ffmpeg
def test_media_outside_allowed_roots(media, tmp_path, monkeypatch):
    config = RuntimeConfig.from_env(
        {"FCP_MCP_OUTPUT_DIR": str(tmp_path), "FCP_MCP_ALLOWED_ROOTS": str(tmp_path),
         "FCP_MCP_PROFILE": "full"}, home=tmp_path)
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))
    shutil.copy2(FIXTURE, tmp_path / "v.fcpxml")
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_add_connected_clip(
            str(tmp_path / "v.fcpxml"), str(media["still"]), "3601s", "1s"
        )
    assert caught.value.code is ErrorCode.PATH_OUTSIDE_SCOPE


# --- adjustments -----------------------------------------------------------------


def test_volume_static_and_ducking_keyframes_in_dtd_order(source, tmp_path):
    first, out = tmp_path / "t.fcpxml", tmp_path / "vol.fcpxml"
    server.fcpxml_set_clip_transform(str(source), "Talk", position_y=-25, output_path=str(first))
    result = server.fcpxml_set_clip_volume(
        str(first), "Talk", gain_db=-3,
        keyframes_json='[{"time": "10s", "value": 0}, {"time": "11s", "value": "-18dB",'
                       ' "interp": "ease"}]',
        output_path=str(out),
    ).structured
    talk = _talk(out)
    assert [c.tag for c in talk] == ["adjust-transform", "adjust-volume", "marker"]
    volume = talk.find("adjust-volume")
    assert volume.get("amount") == "-3dB"
    assert [k.attrib for k in volume.findall("param[@name='amount']/keyframeAnimation/keyframe")] == [
        {"time": "10s", "value": "0dB"}, {"time": "11s", "value": "-18dB", "interp": "ease"},
    ]
    assert (result.operation, result.replaced, result.keyframe_count) == ("volume", True, 2)
    _assert_valid(out)


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (lambda p, o: server.fcpxml_set_clip_volume(p, "Talk", keyframes_json='[{"time": "10s", "value": "loud"}]', output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_set_clip_volume(p, "Talk", keyframes_json='[{"time": "0s", "value": 1}]', output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_set_clip_volume(p, "Gap", output_path=o), ErrorCode.UNSUPPORTED_CONTRACT),
        (lambda p, o: server.fcpxml_set_clip_crop(p, "Talk", left=-1, output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_set_clip_crop(p, "Talk", mode="pan", output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_set_clip_blend(p, "Talk", opacity=1.5, output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_set_clip_blend(p, "Talk", opacity_keyframes_json='[{"time": "10s", "value": "x"}]', output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_add_effect_param_keyframes(p, "Talk", "Nope", "9999/1", '[{"time": "10s", "value": 1}]', output_path=o), ErrorCode.TARGET_NOT_FOUND),
        (lambda p, o: server.fcpxml_add_effect_param_keyframes(p, "Talk", "", "9999/1", '[{"time": "10s", "value": 1}]', output_path=o), ErrorCode.INVALID_ARGUMENTS),
        (lambda p, o: server.fcpxml_add_effect_param_keyframes(p, "Talk", "x", "9999/1", '[{"time": "10s", "value": [1]}]', output_path=o), ErrorCode.INVALID_ARGUMENTS),
    ],
)
def test_adjustment_errors_write_nothing(source, tmp_path, call, code):
    out = tmp_path / "never.fcpxml"
    with pytest.raises(FCPMCPError) as caught:
        call(str(source), str(out))
    assert caught.value.code is code
    assert not out.exists()


@pytest.mark.parametrize("mode", ["trim", "crop"])
def test_crop_modes_replace_and_order(source, tmp_path, mode):
    first, out = tmp_path / "c1.fcpxml", tmp_path / "c2.fcpxml"
    server.fcpxml_set_clip_crop(str(source), "Talk", left=5, output_path=str(first))
    result = server.fcpxml_set_clip_crop(
        str(first), "Talk", left=10, right=10, top=2, mode=mode, occurrence=1,
        output_path=str(out),
    ).structured
    crop = _talk(out).findall("adjust-crop")
    assert len(crop) == 1 and crop[0].get("mode") == mode
    assert crop[0].find(f"{mode}-rect").attrib == {
        "left": "10", "top": "2", "right": "10", "bottom": "0",
    }
    assert _talk(out)[0].tag == "adjust-crop"
    assert result.replaced is True
    _assert_valid(out)


def test_blend_with_mode_and_opacity_keyframes(source, tmp_path):
    out = tmp_path / "blend.fcpxml"
    result = server.fcpxml_set_clip_blend(
        str(source), "Talk", opacity=0.6, blend_mode="Screen",
        opacity_keyframes_json='[{"time": "10s", "value": 0}, {"time": "21/2s", "value": 0.6}]',
        output_path=str(out),
    ).structured
    blend = _talk(out).find("adjust-blend")
    assert (blend.get("amount"), blend.get("mode")) == ("0.6", "Screen")
    assert len(blend.findall("param/keyframeAnimation/keyframe")) == 2
    assert result.attributes == {"amount": "0.6", "mode": "Screen"}
    _assert_valid(out)


def test_effect_param_keyframes_by_name_and_uid(source, tmp_path):
    steps = [tmp_path / f"e{n}.fcpxml" for n in range(4)]
    server.fcpxml_add_video_effect(str(source), "Talk", "Look", EFFECT_UID, output_path=str(steps[0]))
    server.fcpxml_add_video_effect(str(steps[0]), "Talk", "Look", EFFECT_UID, output_path=str(steps[1]))
    server.fcpxml_add_effect_param_keyframes(
        str(steps[1]), "Talk", "Look", "9999/1/59/63", '[{"time": "10s", "value": 100}]',
        param_name="Brightness", output_path=str(steps[2]),
    )
    result = server.fcpxml_add_effect_param_keyframes(
        str(steps[2]), "Talk", EFFECT_UID, "9999/1/59/63",
        '[{"time": "10s", "value": 100}, {"time": "12s", "value": "40"}]',
        effect_occurrence=1, output_path=str(steps[3]),
    ).structured
    filters = _talk(steps[3]).findall("filter-video")
    params = filters[0].findall("param")
    assert len(params) == 1 and params[0].get("key") == "9999/1/59/63"
    assert params[0].get("name") == "9999/1/59/63"  # replaced; name defaults to the key
    assert len(params[0].findall("keyframeAnimation/keyframe")) == 2
    assert filters[1].findall("param") == []
    assert result.replaced is True and result.adjustment == "filter-video"
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_add_effect_param_keyframes(
            str(steps[3]), "Talk", "Look", "9999/1", '[{"time": "10s", "value": 1}]',
            effect_occurrence=3, output_path=str(tmp_path / "n.fcpxml"),
        )
    assert caught.value.code is ErrorCode.TARGET_NOT_FOUND
    _assert_valid(steps[3])


# --- batch ---------------------------------------------------------------------------


@needs_ffmpeg
def test_batch_matches_single_tools(media, source, tmp_path):
    ops = [
        {"op": "add_connected_clip", "media_path": str(media["broll"]),
         "timeline_offset": "3602s", "duration": "2s", "lane": 1},
        {"op": "set_clip_crop", "clip_name": "broll", "left": 10},
        {"op": "set_clip_blend", "clip_name": "broll", "opacity": 0.5},
        {"op": "set_clip_volume", "clip_name": "Talk",
         "keyframes_json": [{"time": "10s", "value": 0}, {"time": "11s", "value": -12}]},
        {"op": "add_video_effect", "clip_name": "Talk", "effect_name": "Look",
         "effect_uid": EFFECT_UID},
        {"op": "add_effect_param_keyframes", "clip_name": "Talk", "effect": "Look",
         "param_key": "9999/1", "keyframes_json": [{"time": "10s", "value": 1}]},
    ]
    batch = tmp_path / "batch.fcpxml"
    outcome = server.fcpxml_compose_batch(str(source), json.dumps(ops), str(batch))
    assert [r.element_type for r in outcome.structured.operations] == [
        "asset-clip", "adjust-crop", "adjust-blend", "adjust-volume", "filter-video", "param",
    ]
    steps = [tmp_path / f"s{n}.fcpxml" for n in range(6)]
    server.fcpxml_add_connected_clip(str(source), str(media["broll"]), "3602s", "2s", lane=1,
                                     output_path=str(steps[0]))
    server.fcpxml_set_clip_crop(str(steps[0]), "broll", left=10, output_path=str(steps[1]))
    server.fcpxml_set_clip_blend(str(steps[1]), "broll", opacity=0.5, output_path=str(steps[2]))
    server.fcpxml_set_clip_volume(
        str(steps[2]), "Talk",
        keyframes_json='[{"time": "10s", "value": 0}, {"time": "11s", "value": -12}]',
        output_path=str(steps[3]),
    )
    server.fcpxml_add_video_effect(str(steps[3]), "Talk", "Look", EFFECT_UID, output_path=str(steps[4]))
    server.fcpxml_add_effect_param_keyframes(
        str(steps[4]), "Talk", "Look", "9999/1", '[{"time": "10s", "value": 1}]',
        output_path=str(steps[5]),
    )
    assert ElementTree.canonicalize(from_file=str(batch)) == ElementTree.canonicalize(
        from_file=str(steps[5])
    )
    _assert_valid(batch)


def test_media_operations_need_a_resolver():
    with pytest.raises(FCPMCPError) as caught:
        compose_ops.parse_operations(json.dumps([
            {"op": "add_connected_clip", "media_path": "/x.mov", "timeline_offset": "0s",
             "duration": "1s"},
        ]))
    assert caught.value.code is ErrorCode.UNSUPPORTED_CONTRACT


@needs_ffmpeg
@pytest.mark.asyncio
async def test_wire_result_contracts(media, source, tmp_path):
    from fcp_mcp.result_models.fcpxml import (
        ClipAdjustmentMutationResult,
        ConnectedMediaMutationResult,
    )

    definitions = {tool.name: tool for tool in await server.mcp.list_tools()}
    clip = await server.mcp.call_tool("fcpxml_add_connected_clip", {
        "path": str(source), "media_path": str(media["still"]), "timeline_offset": "3601s",
        "duration": "1s", "output_path": str(tmp_path / "w1.fcpxml"),
    })
    assert ConnectedMediaMutationResult.model_validate(clip.structured_content).is_still
    crop = await server.mcp.call_tool("fcpxml_set_clip_crop", {
        "path": str(source), "clip_name": "Talk", "left": 5,
        "output_path": str(tmp_path / "w2.fcpxml"),
    })
    assert ClipAdjustmentMutationResult.model_validate(crop.structured_content).operation == "crop"
    for name, model in (("fcpxml_add_connected_clip", "ConnectedMediaMutationResult"),
                        ("fcpxml_set_clip_volume", "ClipAdjustmentMutationResult"),
                        ("fcpxml_set_clip_crop", "ClipAdjustmentMutationResult"),
                        ("fcpxml_set_clip_blend", "ClipAdjustmentMutationResult"),
                        ("fcpxml_add_effect_param_keyframes", "ClipAdjustmentMutationResult")):
        assert definitions[name].output_schema["title"] == model
