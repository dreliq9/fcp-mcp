"""Native FCPXML captions: parsing, re-chunking, anchoring, and the tools."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcpxml import captions
from fcp_mcp.fcpxml.time_utils import RationalTime
from fcp_mcp.fcpxml.validator import FCPXMLValidator
from fcp_mcp.security.paths import PathPolicy
from scripts.apple_dtd_gate import validate_fcpxml

FIXTURE = Path(__file__).parent / "fixtures" / "vertical_composition.fcpxml"
SRT = (
    "﻿1\r\n00:00:00,500 --> 00:00:02,000\r\n<i>Olá</i> mundo, isto é\r\n"
    "um teste &amp; mais\r\n\r\n2\r\n00:00:11,000 --> 00:00:13,250\r\nSegundo clipe\r\n"
)
VTT = (
    "WEBVTT\n\nNOTE a comment\n\nintro\n00:01.000 --> 00:02.500 align:start\n"
    "<v Ana>Oi <c.yellow>pessoal</c></v>\n\n01:00:00.000 --> 01:00:01.000\nfim\n"
)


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


# --- parsing -------------------------------------------------------------------------


def test_srt_with_bom_crlf_markup_and_entities():
    cues = captions.parse_subtitles(SRT)
    assert [(c.start, c.end) for c in cues] == [
        (RationalTime(500, 1000), RationalTime(2000, 1000)),
        (RationalTime(11000, 1000), RationalTime(13250, 1000)),
    ]
    assert cues[0].text == "Olá mundo, isto é\num teste & mais"
    assert cues[1].text == "Segundo clipe"


def test_webvtt_header_notes_identifiers_settings_and_voice_tags():
    cues = captions.parse_subtitles(VTT)
    assert [c.text for c in cues] == ["Oi pessoal", "fim"]
    assert cues[0].start == RationalTime(1000, 1000)
    assert cues[1].start == RationalTime(3600000, 1000)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "WEBVTT\n\nNOTE only\n",
        "1\n00:00:02,000 --> 00:00:01,000\nbackwards\n",
        "1\n00:00:01,000 --> 00:00:02,000\n<i></i>\n",
        "1\n00:61:00,000 --> 00:62:00,000\nbad minutes\n",
        "1\n1.5 --> 2\nnot a timestamp\n",
    ],
)
def test_invalid_subtitles_are_rejected(content):
    with pytest.raises(FCPMCPError) as caught:
        captions.parse_subtitles(content)
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS


def test_cues_json_accepts_fcpxml_and_clock_times():
    cues = captions.parse_cues_json(
        '[{"start": "1/2s", "end": "00:00:02,000", "text": "a"}]'
    )
    assert (cues[0].start, cues[0].end) == (RationalTime(1, 2), RationalTime(2000, 1000))


@pytest.mark.parametrize(
    "raw",
    [
        "[]", "{}", "nope", '[{"start": "0s", "end": "1s"}]',
        '[{"start": "0s", "end": "1s", "text": 3}]',
        '[{"start": "0s", "end": "1s", "text": "a", "x": 1}]',
        '[{"start": "xs", "end": "1s", "text": "a"}]',
    ],
)
def test_invalid_cues_json(raw):
    with pytest.raises(FCPMCPError):
        captions.parse_cues_json(raw)


def test_cue_count_limit(monkeypatch):
    monkeypatch.setattr(captions, "MAX_CUES", 1)
    with pytest.raises(FCPMCPError, match="more than 1 cues"):
        captions.parse_cues_json(
            json.dumps([{"start": "0s", "end": "1s", "text": "a"}] * 2)
        )
    with pytest.raises(FCPMCPError, match="more than 1 cues"):
        captions.parse_subtitles(
            "1\n00:00:00,000 --> 00:00:01,000\na\n\n2\n00:00:01,000 --> 00:00:02,000\nb\n"
        )


# --- re-chunking ---------------------------------------------------------------------


def test_rechunk_keeps_every_word_and_shares_time_by_characters():
    cue = captions.Cue(RationalTime(0, 1), RationalTime(10, 1), "aa bb\ncccc dddddddddd e")
    chunks = captions.rechunk([cue], max_words=2)
    assert [c.text for c in chunks] == ["aa bb", "cccc dddddddddd", "e"]
    assert " ".join(c.text for c in chunks).split() == cue.text.split()
    # 4, 14 and 1 characters of 19 -> 40/19, 140/19, 10/19 seconds
    assert [c.end - c.start for c in chunks] == [
        RationalTime(40, 19), RationalTime(140, 19), RationalTime(10, 19),
    ]
    assert chunks[0].start == cue.start and chunks[-1].end == cue.end


def test_rechunk_by_characters_never_splits_a_long_word():
    cue = captions.Cue(RationalTime(0, 1), RationalTime(3, 1), "a supercalifragilistic b c")
    assert [c.text for c in captions.rechunk([cue], max_chars=5)] == [
        "a", "supercalifragilistic", "b c",
    ]
    assert captions.rechunk([cue]) == [cue]
    with pytest.raises(FCPMCPError):
        captions.rechunk([cue], max_words=-1)


def test_frame_snapping_minimum_duration_and_no_overlap():
    frame = RationalTime(1, 30)
    cues = [
        captions.Cue(RationalTime(1, 100), RationalTime(2, 100), "tiny"),
        captions.Cue(RationalTime(10, 30), RationalTime(11, 30), "next"),
        captions.Cue(RationalTime(60, 30), RationalTime(61, 30), "last"),
    ]
    fitted = captions.fit_to_frames(cues, frame, RationalTime(1, 1))
    assert fitted[0].start == RationalTime(0, 30)
    assert fitted[0].end == RationalTime(10, 30)  # stopped at the next caption
    assert fitted[1].end == RationalTime(40, 30)  # extended to 1 s
    assert fitted[2].end == RationalTime(90, 30)
    unsnapped = captions.fit_to_frames(cues[:1], frame, None)
    assert unsnapped[0].end - unsnapped[0].start == frame  # at least one frame


# --- the tool ----------------------------------------------------------------------


def test_srt_file_becomes_anchored_native_captions(source, tmp_path):
    srt = tmp_path / "talk.srt"
    srt.write_bytes(SRT.encode("utf-8"))
    out = tmp_path / "captioned.fcpxml"
    original = source.read_bytes()

    outcome = server.fcpxml_add_captions(
        str(source), source_path=str(srt), max_words=3, font_size=48,
        background_color="0 0 0 0.6", bold=True, output_path=str(out),
    )

    assert source.read_bytes() == original
    result = outcome.structured
    assert (result.source_cue_count, result.caption_count) == (2, 4)
    assert result.role == "iTT?captionFormat=ITT.pt-BR"
    spine = list(ElementTree.parse(out).getroot().find(".//spine"))
    talk_captions = spine[0].findall("caption")
    assert [c.get("name") for c in talk_captions] == [
        "Olá mundo, isto", "é um teste", "& mais",
    ]
    first = talk_captions[0]
    # fixture: Talk offset 3600s, start 10s; cue at 0.5 s of the sequence
    assert first.get("offset") == "21/2s"
    assert first.get("lane") == "1"
    assert first.find("text").get("placement") == "bottom"
    assert first.find("text/text-style").text == "Olá mundo, isto"
    assert first.find("text-style-def/text-style").attrib == {
        "fontSize": "48", "backgroundColor": "0 0 0 0.6", "bold": "1",
    }
    assert [c.tag for c in spine[0]] == ["adjust-volume", "caption", "caption", "caption", "marker"]
    # second cue (11 s) falls in the gap (offset 3610s, start 3600s)
    gap_caption = spine[1].find("caption")
    assert gap_caption.get("offset") == "3601s"
    assert result.parent_count == 2
    _assert_valid(out)


def test_inline_srt_format_top_placement_rejected_and_custom_role(source, tmp_path):
    cues = '[{"start": "0s", "end": "1s", "text": "a"}]'
    with pytest.raises(FCPMCPError):
        server.fcpxml_add_captions(
            str(source), cues_json=cues, caption_format="srt", placement="top",
            output_path=str(tmp_path / "n.fcpxml"),
        )
    out = tmp_path / "srt.fcpxml"
    result = server.fcpxml_add_captions(
        str(source), cues_json=cues, caption_format="srt", language="en", role_name="Legendas",
        lane=2, output_path=str(out),
    ).structured
    caption = ElementTree.parse(out).getroot().find(".//caption")
    assert caption.get("role") == result.role == "Legendas?captionFormat=SRT.en"
    assert caption.find("text").attrib == {}
    _assert_valid(out)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"cues_json": "[]", "source_path": "x.srt"},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "caption_format": "608"},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "language": "pt_BR!"},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "lane": 0},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "role_name": "a.b"},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "min_duration": "0s"},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "font_size": -1},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "bold": "yes"},
        {"cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]', "max_chars": -2},
    ],
)
def test_invalid_arguments_write_nothing(source, tmp_path, kwargs):
    out = tmp_path / "never.fcpxml"
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_add_captions(str(source), output_path=str(out), **kwargs)
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS
    assert not out.exists()


def test_cue_past_the_timeline_names_its_index(source, tmp_path):
    cues = json.dumps([
        {"start": "0s", "end": "1s", "text": "ok"},
        {"start": "100s", "end": "101s", "text": "late"},
    ])
    out = tmp_path / "never.fcpxml"
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_add_captions(str(source), cues_json=cues, output_path=str(out))
    assert caught.value.code is ErrorCode.TARGET_NOT_FOUND
    assert "caption 1 at" in caught.value.message
    assert not out.exists()


def test_source_file_limits(source, tmp_path, monkeypatch):
    big = tmp_path / "big.srt"
    big.write_text(SRT, encoding="utf-8")
    monkeypatch.setattr(captions, "MAX_SOURCE_BYTES", 10)
    with pytest.raises(FCPMCPError, match="exceeds 10 bytes"):
        server.fcpxml_add_captions(str(source), source_path=str(big))
    latin = tmp_path / "latin.srt"
    latin.write_bytes("1\n00:00:00,000 --> 00:00:01,000\nol\xe1\n".encode("latin-1"))
    monkeypatch.setattr(captions, "MAX_SOURCE_BYTES", 10_000)
    with pytest.raises(FCPMCPError, match="UTF-8"):
        server.fcpxml_add_captions(str(source), source_path=str(latin))


def test_batch_add_captions_matches_the_single_tool(source, tmp_path):
    cues = [{"start": "1/2s", "end": "2s", "text": "um dois tres quatro"}]
    single = tmp_path / "single.fcpxml"
    batch = tmp_path / "batch.fcpxml"
    server.fcpxml_add_captions(
        str(source), cues_json=json.dumps(cues), max_words=2, output_path=str(single)
    )
    outcome = server.fcpxml_compose_batch(
        str(source),
        json.dumps([{"op": "add_captions", "cues_json": cues, "max_words": 2}]),
        str(batch),
    )
    assert outcome.structured.operations[0].element_type == "caption"
    assert outcome.structured.operations[0].target == "2 captions"
    assert ElementTree.canonicalize(from_file=str(single)) == ElementTree.canonicalize(
        from_file=str(batch)
    )
    with pytest.raises(FCPMCPError) as caught:
        server.fcpxml_compose_batch(
            str(source), json.dumps([{"op": "add_captions", "source_path": "x.srt"}]),
            str(tmp_path / "n.fcpxml"),
        )
    assert caught.value.details["operation_index"] == 0


@pytest.mark.asyncio
async def test_wire_result_contract(source, tmp_path):
    from fcp_mcp.result_models.fcpxml import CaptionsMutationResult

    result = await server.mcp.call_tool(
        "fcpxml_add_captions",
        {
            "path": str(source),
            "cues_json": '[{"start": "0s", "end": "1s", "text": "a"}]',
            "output_path": str(tmp_path / "wire.fcpxml"),
        },
    )
    assert result.is_error is False
    definitions = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert definitions["fcpxml_add_captions"].output_schema["title"] == "CaptionsMutationResult"
    model = CaptionsMutationResult.model_validate(result.structured_content)
    assert model.caption_count == 1 and model.captions_truncated is False
    assert CaptionsMutationResult.model_config["frozen"] is True
