"""fcpxml_create_from_cut_list: editable projects from sources and a cut list."""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcpxml import cut_list
from fcp_mcp.fcpxml.validator import FCPXMLValidator
from fcp_mcp.media import ffprobe
from fcp_mcp.security.paths import PathPolicy
from scripts.apple_dtd_gate import validate_fcpxml


def _ffmpeg() -> str | None:
    try:
        return ffprobe._find_ffmpeg()
    except FCPMCPError:
        return None


FFMPEG = _ffmpeg()
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg/ffprobe not installed")


def _dtd_dirs() -> list[Path]:
    return sorted(
        Path("/Applications").glob(
            "Final Cut Pro*.app/Contents/Frameworks/Interchange.framework/Versions/A/Resources"
        )
    )


def _assert_valid(path: Path) -> None:
    assert FCPXMLValidator().validate_file(path).valid
    for resources in _dtd_dirs():
        for version in ("1_11", "1_15"):
            dtd = resources / f"FCPXMLv{version}.dtd"
            if not dtd.is_file():
                continue
            candidate = path.with_name(f"{path.stem}-{version}.fcpxml")
            candidate.write_text(
                path.read_text(encoding="utf-8").replace(
                    'fcpxml version="1.11"', f'fcpxml version="{version.replace("_", ".")}"'
                ),
                encoding="utf-8",
            )
            validate_fcpxml(candidate, dtd_path=dtd)


def _make(path: Path, *arguments: str, rate: str = "30") -> Path:
    subprocess.run(
        [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate={rate}:duration=4",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4:sample_rate=48000",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            *arguments, str(path),
        ],
        check=True,
        timeout=60,
    )
    return path


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, Path]:
    if FFMPEG is None:
        pytest.skip("ffmpeg/ffprobe not installed")
    folder = tmp_path_factory.mktemp("cut-media")
    cam = _make(folder / "cam.mov")
    phone = folder / "phone.mov"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-display_rotation", "90",
         "-i", str(cam), "-c", "copy", str(phone)],
        check=True,
        timeout=60,
    )
    ntsc = _make(folder / "ntsc.mov", "-timecode", "01:00:00:00", rate="30000/1001")
    return {"folder": folder, "cam": cam, "phone": phone, "ntsc": ntsc}


@pytest.fixture
def policy(media, tmp_path, monkeypatch) -> Path:
    config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": f"{tmp_path}:{media['folder']}",
            "FCP_MCP_PROFILE": "full",
        },
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))
    return tmp_path


def _cut(media, ranges, **extra) -> str:
    return json.dumps({
        "version": 1,
        "sources": {key: str(media[key]) for key in ("cam", "phone", "ntsc")},
        "grade": {"look": "x"},
        "ranges": ranges,
        **extra,
    })


# --- the tool with real (synthetic) media -----------------------------------------


@needs_ffmpeg
def test_builds_contiguous_editable_clips_with_rotation_timecode_and_gain(media, policy):
    out = policy / "cut.fcpxml"
    ranges = [
        {"id": "r1", "source": "cam", "start": 0.51, "end": 1.2, "beat": "hook",
         "quote": "Hello", "reason": "why", "gain_db": -3},
        {"id": "r2", "source": "phone", "start": 1, "end": 2.5, "note": "phone take"},
        {"source": "ntsc", "start": "1/2s", "end": 2,
         "quote": "a long quote that becomes the clip name when nothing else is given"},
        {"beat": "outro", "source": "cam", "start": 3, "end": 4.02},
    ]
    outcome = server.fcpxml_create_from_cut_list(
        cut_list_json=_cut(media, ranges, output={"width": 1080, "height": 1920}),
        project_name="Cut Test", output_path=str(out),
    )

    result = outcome.structured
    assert (result.width, result.height, result.frame_duration) == (1080, 1920, "1/30s")
    sources = {s.id: s for s in result.sources}
    phone = sources["phone"]
    assert (phone.rotation, phone.coded_width, phone.coded_height) == (90, 320, 180)
    assert (phone.width, phone.height) == (180, 320)
    assert sources["ntsc"].frame_duration == "1001/30000s"
    assert sources["ntsc"].timecode_start == "18018/5s"  # 108000 frames at 29.97
    assert [c.name for c in result.clips] == [
        "r1", "r2", "a long quote that becomes the clip name", "outro",
    ]
    assert [c.offset for c in result.clips] == ["0s", "7/10s", "11/5s", "37/10s"]
    assert [c.duration for c in result.clips] == ["7/10s", "3/2s", "3/2s", "1s"]
    assert result.sequence_duration == "47/10s"
    root = ElementTree.parse(out).getroot()
    assets = root.findall("resources/asset")
    assert len(assets) == 3  # one per source
    phone_format = next(
        f for f in root.findall("resources/format")
        if f.get("id") == next(a for a in assets if a.get("name") == "phone").get("format")
    )
    assert (phone_format.get("width"), phone_format.get("height")) == ("180", "320")
    clips = list(root.find(".//spine"))
    assert clips[0].get("start") == "1/2s"  # 0.51 s snapped to frame 15
    assert clips[0].find("adjust-volume").get("amount") == "-3dB"
    assert clips[1].find("note").text == "phone take"
    assert clips[2].get("start") == "7208201/2000s"  # 01:00:00:00 + 15 frames at 29.97
    assert clips[3].get("duration") == "1s"  # end 4.02 clamped to the 4 s source
    assert root.find(".//sequence").get("duration") == "47/10s"
    _assert_valid(out)


@needs_ffmpeg
def test_video_source_takes_picture_from_another_source(media, policy):
    out = policy / "split.fcpxml"
    ranges = [{"id": "two-cam", "source": "cam", "start": 2, "end": 3,
               "video_source": "phone", "gain_db": 2.5}]
    result = server.fcpxml_create_from_cut_list(
        cut_list_json=_cut(media, ranges), output_path=str(out)
    ).structured

    assert result.clips[0].element_type == "clip"
    assert result.clips[0].video_source == "phone"
    clip = ElementTree.parse(out).getroot().find(".//spine/clip")
    assert [child.tag for child in clip] == ["adjust-volume", "video"]
    video = clip.find("video")
    audio = video.find("audio")
    assets = {a.get("name"): a.get("id") for a in ElementTree.parse(out).getroot().iter("asset")}
    assert video.get("ref") == assets["phone"] and audio.get("ref") == assets["cam"]
    assert (audio.get("lane"), audio.get("offset"), audio.get("start")) == ("-1", "2s", "2s")
    # sequence size defaults to the first source's displayed size
    assert (result.width, result.height) == (320, 180)
    _assert_valid(out)


@needs_ffmpeg
def test_cut_list_file_and_frame_rate_argument(media, policy):
    path = policy / "cut.json"
    path.write_text(_cut(media, [{"source": "cam", "start": 0, "end": 1}]), encoding="utf-8")
    result = server.fcpxml_create_from_cut_list(
        cut_list_path=str(path), frame_rate="29.97", width=1080, height=1920,
        output_path=str(policy / "file.fcpxml"),
    ).structured
    assert result.frame_duration == "1001/30000s"
    assert result.clips[0].duration == "1001/1000s"  # 30 source frames on the 29.97 grid


@needs_ffmpeg
@pytest.mark.parametrize(
    ("ranges", "message"),
    [
        ([{"source": "cam", "start": 1, "end": 9}], "past the end"),
        ([{"source": "cam", "start": 1, "end": 2, "video_source": "phone"},
          {"source": "cam", "start": 3.5, "end": 4, "video_source": "ntsc"}], None),
    ],
)
def test_range_past_source_end(media, policy, ranges, message):
    if message is None:
        server.fcpxml_create_from_cut_list(
            cut_list_json=_cut(media, ranges), output_path=str(policy / "ok.fcpxml")
        )
        return
    with pytest.raises(FCPMCPError, match=message):
        server.fcpxml_create_from_cut_list(
            cut_list_json=_cut(media, ranges), output_path=str(policy / "never.fcpxml")
        )
    assert not (policy / "never.fcpxml").exists()


@needs_ffmpeg
def test_media_outside_allowed_roots_is_refused(media, tmp_path, monkeypatch):
    config = RuntimeConfig.from_env(
        {"FCP_MCP_OUTPUT_DIR": str(tmp_path), "FCP_MCP_ALLOWED_ROOTS": str(tmp_path),
         "FCP_MCP_PROFILE": "full"},
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_create_from_cut_list(
            cut_list_json=_cut(media, [{"source": "cam", "start": 0, "end": 1}])
        )
    assert caught.value.code is ErrorCode.PATH_OUTSIDE_SCOPE


@needs_ffmpeg
@pytest.mark.asyncio
async def test_wire_result_contract(media, policy):
    from fcp_mcp.result_models.fcpxml import CutListProjectResult

    result = await server.mcp.call_tool(
        "fcpxml_create_from_cut_list",
        {"cut_list_json": _cut(media, [{"source": "cam", "start": 0, "end": 1}]),
         "output_path": str(policy / "wire.fcpxml")},
    )
    assert result.is_error is False
    definitions = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert (
        definitions["fcpxml_create_from_cut_list"].output_schema["title"]
        == "CutListProjectResult"
    )
    model = CutListProjectResult.model_validate(result.structured_content)
    assert model.range_count == 1 and model.clips_truncated is False


# --- argument validation (no media needed) -------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"cut_list_json": "{}", "cut_list_path": "x.json"},
        {"cut_list_json": "{}", "width": 1080},
        {"cut_list_json": "{}", "width": -1, "height": 5},
        {"cut_list_json": "{}", "project_name": " "},
        {"cut_list_json": "{}", "frame_rate": "fast"},
    ],
)
def test_tool_argument_errors(kwargs):
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_create_from_cut_list(**kwargs)
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("nope", "valid JSON"),
        ("[]", "JSON object"),
        ('{"ranges": []}', "sources"),
        ('{"sources": {"a": "/x"}, "ranges": []}', "ranges"),
        ('{"sources": {"a": 3}, "ranges": [1]}', "map ids"),
        ('{"sources": {"a": "/x"}, "ranges": [3]}', "must be an object"),
        ('{"sources": {"a": "/x"}, "ranges": [{"source": "b", "start": 0, "end": 1}]}',
         "not a key"),
        (('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": 0, "end": 1, '
          '"video_source": "z"}]}'), "video_source"),
        ('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": 2, "end": 1}]}',
         "start < end"),
        ('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": -1, "end": 1}]}',
         "start < end"),
        ('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": "x", "end": 1}]}',
         "seconds or an FCPXML time"),
        ('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": "xs", "end": 1}]}',
         "valid FCPXML time"),
        ('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": true, "end": 1}]}',
         "seconds"),
        (('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": 0, "end": 1, '
          '"gain_db": "loud"}]}'), "gain_db"),
        (('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": 0, "end": 1}], '
          '"output": 5}'), "output"),
        (('{"sources": {"a": "/x"}, "ranges": [{"source": "a", "start": 0, "end": 1}], '
          '"output": {"width": 0, "height": 5}}'), "positive"),
    ],
)
def test_cut_list_validation(raw, message):
    with pytest.raises(FCPMCPError, match=message):
        cut_list.parse_cut_list(raw)


def test_cut_list_limits(monkeypatch):
    monkeypatch.setattr(cut_list, "MAX_RANGES", 1)
    ranges = [{"source": "a", "start": 0, "end": 1}] * 2
    with pytest.raises(FCPMCPError, match="more than 1 ranges"):
        cut_list.parse_cut_list(json.dumps({"sources": {"a": "/x"}, "ranges": ranges}))
    monkeypatch.setattr(cut_list, "MAX_SOURCES", 1)
    with pytest.raises(FCPMCPError, match="more than 1 sources"):
        cut_list.parse_cut_list(
            json.dumps({"sources": {"a": "/x", "b": "/y"}, "ranges": ranges[:1]})
        )
    monkeypatch.setattr(cut_list, "MAX_CUT_LIST_BYTES", 10)
    with pytest.raises(FCPMCPError, match="exceeds 10 bytes"):
        cut_list.parse_cut_list(json.dumps({"sources": {"a": "/x"}, "ranges": ranges[:1]}))


def test_names_and_tolerated_keys():
    parsed = cut_list.parse_cut_list(json.dumps({
        "sources": {"a": "/x"},
        "ranges": [
            {"source": "a", "start": 0, "end": 1, "id": 7},
            {"source": "a", "start": 1.5, "end": 2, "unknown": {"deep": True}},
            {"source": "a", "start": 2, "end": 3, "video_source": "a"},
        ],
        "output": {},
    }))
    assert [r.name for r in parsed.ranges] == ["7", "a 1.50s", "a 2.00s"]
    assert parsed.ranges[2].video_source is None  # same source: plain clip
    assert parsed.output is None


# --- probing and timing helpers ----------------------------------------------------


def _probe(**video) -> dict:
    stream = {"codec_type": "video", "width": 1920, "height": 1080,
              "r_frame_rate": "30000/1001", **video}
    return {"streams": [stream, {"codec_type": "audio", "channels": 2, "sample_rate": "48000"}],
            "format": {"duration": "10.0"}}


@pytest.mark.parametrize(
    ("video", "rotation", "size"),
    [
        ({"side_data_list": [{"rotation": -90}]}, 270, (1080, 1920)),
        ({"tags": {"rotate": "90"}}, 90, (1080, 1920)),
        ({"tags": {"rotate": "180"}}, 180, (1920, 1080)),
        ({"side_data_list": [{"rotation": "bad"}], "tags": {"rotate": "x"}}, 0, (1920, 1080)),
    ],
)
def test_rotation_from_display_matrix_or_tag(video, rotation, size):
    info = cut_list.media_info_from_probe(Path("/m.mov"), _probe(**video))
    assert info.rotation == rotation
    assert (info.width, info.height) == size
    assert info.frame_duration == Fraction(1001, 30000)
    assert (info.audio_channels, info.audio_rate) == (2, 48000)


def test_audio_only_and_missing_duration():
    info = cut_list.media_info_from_probe(
        Path("/a.wav"),
        {"streams": [{"codec_type": "audio", "channels": 1, "sample_rate": "44100"}],
         "format": {"duration": "3.5", "tags": {"timecode": "00:00:01:00"}}},
    )
    assert (info.has_video, info.has_audio, info.width) == (False, True, 0)
    with pytest.raises(FCPMCPError):
        cut_list.media_info_from_probe(Path("/x.mov"), {"streams": [], "format": {}})
    with pytest.raises(FCPMCPError):
        cut_list.media_info_from_probe(Path("/x.mov"), {"streams": [], "format": {"duration": "0"}})


def test_timecodes_including_drop_frame():
    ntsc = Fraction(1001, 30000)
    assert cut_list.timecode_seconds("01:00:00:00", Fraction(1, 25)) == 3600
    assert cut_list.timecode_seconds("01:00:00:00", ntsc) == 108000 * ntsc
    # drop frame: 01:00:00;00 is frame 107892
    assert cut_list.timecode_seconds("01:00:00;00", ntsc) == 107892 * ntsc
    assert cut_list.timecode_seconds("garbage", ntsc) == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("29.97", Fraction(1001, 30000)), ("30", Fraction(1, 30)), ("25", Fraction(1, 25)),
        ("30000/1001", Fraction(1001, 30000)), ("1001/30000s", Fraction(1001, 30000)),
        ("12", Fraction(1, 12)),
    ],
)
def test_frame_rates(raw, expected):
    assert cut_list.parse_frame_rate(raw) == expected


@pytest.mark.parametrize("raw", ["0", "x/2", "0s", "-1/30s", "abc", "30/0"])
def test_bad_frame_rates(raw):
    with pytest.raises(FCPMCPError):
        cut_list.parse_frame_rate(raw)


def test_build_without_size_or_split_media_errors():
    audio_only = cut_list.media_info_from_probe(
        Path("/a.wav"),
        {"streams": [{"codec_type": "audio", "channels": 2, "sample_rate": "48000"}],
         "format": {"duration": "5"}},
    )
    silent = cut_list.media_info_from_probe(
        Path("/v.mov"),
        {"streams": [{"codec_type": "video", "width": 10, "height": 10, "r_frame_rate": "30/1"}],
         "format": {"duration": "5"}},
    )
    options = {"project_name": "P", "event_name": "E", "format_name": "", "width": 0,
               "height": 0, "frame_duration": None}
    only_audio = cut_list.parse_cut_list(
        json.dumps({"sources": {"a": "/a.wav"}, "ranges": [{"source": "a", "start": 0, "end": 1}]})
    )
    with pytest.raises(FCPMCPError, match="width and height"):
        cut_list.build_document(only_audio, {"a": audio_only}, **options)
    split = cut_list.parse_cut_list(json.dumps({
        "sources": {"a": "/a.wav", "v": "/v.mov"},
        "ranges": [{"source": "v", "start": 0, "end": 1, "video_source": "a"}],
    }))
    with pytest.raises(FCPMCPError, match="no video stream"):
        cut_list.build_document(split, {"a": audio_only, "v": silent}, **options)
    no_sound = cut_list.parse_cut_list(json.dumps({
        "sources": {"v": "/v.mov", "w": "/v.mov"},
        "ranges": [{"source": "v", "start": 0, "end": 1, "video_source": "w"}],
    }))
    with pytest.raises(FCPMCPError, match="no audio stream"):
        cut_list.build_document(no_sound, {"v": silent, "w": silent}, **options)
