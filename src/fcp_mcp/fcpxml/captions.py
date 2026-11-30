"""Native FCPXML captions: cue parsing, re-chunking, and ``<caption>`` emission.

Final Cut Pro stores closed captions and subtitles as ``<caption>`` story
elements (FCPXML 1.8+) anchored to a storyline clip, like connected clips::

    <caption lane="1" offset="12s" name="Hello" duration="2s"
             role="iTT?captionFormat=ITT.pt-BR">
        <text placement="bottom"><text-style ref="ts1">Hello</text-style></text>
        <text-style-def id="ts1"><text-style fontColor="1 1 1 1"/></text-style-def>
    </caption>

The DTD (1.11 through 1.15) defines ``caption (text*, text-style-def*, note?)``
with the clip attributes plus ``role``; ``text@placement`` (top, bottom, left,
right) applies to iTT captions and ``text-style@backgroundColor`` to captions.
The role names the caption format and language as ``<role>?captionFormat=
<FORMAT>.<language>``; ``ITT`` and ``SRT`` are the two formats emitted here.

Cue times are relative to the start of the sequence (the first frame is 0,
whatever the sequence ``tcStart``). Each caption is anchored to the primary
storyline item that covers its start and may run past that item's end.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from xml.etree import ElementTree

from ..contracts import ErrorCode, FCPMCPError
from . import composition
from .time_utils import RationalTime

CAPTION_FORMATS = {"itt": ("iTT", "ITT"), "srt": ("SRT", "SRT")}
PLACEMENTS = ("bottom", "top", "left", "right")
MAX_CUES = 10000
MAX_SOURCE_BYTES = 5 * 1024 * 1024
_TIMESTAMP = re.compile(
    r"^(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,2}):(?P<s>\d{1,2})[,.](?P<ms>\d{1,3})$"
)
_TAG = re.compile(r"<[^>]+>")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


@dataclass(frozen=True)
class Cue:
    start: RationalTime
    end: RationalTime
    text: str


def _invalid(message: str) -> FCPMCPError:
    return FCPMCPError(ErrorCode.INVALID_ARGUMENTS, message)


def parse_timestamp(raw: str) -> RationalTime:
    """Parse ``HH:MM:SS,mmm`` (SRT) or ``[HH:]MM:SS.mmm`` (WebVTT)."""
    match = _TIMESTAMP.match(raw.strip())
    if match is None:
        raise _invalid(f"invalid cue timestamp: {raw!r}")
    hours = int(match.group("h") or 0)
    minutes, seconds = int(match.group("m")), int(match.group("s"))
    if minutes > 59 or seconds > 59:
        raise _invalid(f"invalid cue timestamp: {raw!r}")
    millis = int(match.group("ms").ljust(3, "0"))
    total_ms = ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis
    return RationalTime(total_ms, 1000)


def clean_text(raw: str) -> str:
    """Drop markup (``<i>``, ``<font …>``, WebVTT ``<c.x>``/``<v Name>``) and entities."""
    lines = [html.unescape(_TAG.sub("", line)).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)


def _cue(start: RationalTime, end: RationalTime, text: str, label: str) -> Cue:
    if end <= start:
        raise _invalid(f"{label}: end must be after start")
    if not text:
        raise _invalid(f"{label}: cue text is empty")
    return Cue(start=start, end=end, text=text)


def parse_subtitles(content: str) -> list[Cue]:
    """Parse SRT or WebVTT text (BOM, CRLF and markup tolerated)."""
    text = content.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    blocks = [block for block in re.split(r"\n\s*\n", text) if block.strip()]
    cues: list[Cue] = []
    for block in blocks:
        lines = block.strip("\n").split("\n")
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue  # WEBVTT header, NOTE, STYLE, or a stray index line
        start_raw, _, end_raw = lines[timing_index].partition("-->")
        end_raw = end_raw.strip().split()[0] if end_raw.strip() else ""
        label = f"cue {len(cues) + 1}"
        cues.append(
            _cue(
                parse_timestamp(start_raw),
                parse_timestamp(end_raw),
                clean_text("\n".join(lines[timing_index + 1:])),
                label,
            )
        )
        if len(cues) > MAX_CUES:
            raise _invalid(f"more than {MAX_CUES} cues")
    if not cues:
        raise _invalid("no subtitle cues found")
    return cues


def parse_cues_json(raw: object) -> list[Cue]:
    """``[{"start": "<FCPXML time or HH:MM:SS,mmm>", "end": …, "text": "…"}]``."""
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise _invalid(f"cues_json must be valid JSON: {error.msg}") from error
    if not isinstance(value, list) or not value:
        raise _invalid("cues_json must be a non-empty JSON array")
    if len(value) > MAX_CUES:
        raise _invalid(f"more than {MAX_CUES} cues")
    cues: list[Cue] = []
    for index, item in enumerate(value):
        label = f"cues_json[{index}]"
        if not isinstance(item, dict) or set(item) != {"start", "end", "text"}:
            raise _invalid(f"{label} must be an object with exactly start, end and text")
        if not all(isinstance(item[key], str) for key in ("start", "end", "text")):
            raise _invalid(f"{label} start, end and text must be strings")
        cues.append(
            _cue(_cue_time(item["start"]), _cue_time(item["end"]), clean_text(item["text"]), label)
        )
    return cues


def _cue_time(raw: str) -> RationalTime:
    if raw.endswith("s"):
        try:
            return RationalTime.from_fcpxml(raw)
        except (ValueError, ZeroDivisionError) as error:
            raise _invalid(f"invalid cue time: {raw!r}") from error
    return parse_timestamp(raw)


# --- re-chunking ----------------------------------------------------------------


def _blocks(words: list[str], max_words: int, max_chars: int) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for word in words:
        candidate = [*current, word]
        too_many = max_words and len(candidate) > max_words
        too_long = max_chars and len(" ".join(candidate)) > max_chars
        if current and (too_many or too_long):
            blocks.append(current)
            current = [word]
        else:
            current = candidate
    if current:
        blocks.append(current)
    return blocks


def rechunk(cues: list[Cue], *, max_words: int = 0, max_chars: int = 0) -> list[Cue]:
    """Split cues into blocks of at most ``max_words`` words / ``max_chars`` characters.

    Words are never split or dropped: a single word longer than ``max_chars``
    becomes its own block. Line breaks inside a cue become spaces. Each
    block gets a share of the cue's time proportional to its character count
    (spaces excluded); boundaries keep the cue's exact start and end.
    """
    if max_words < 0 or max_chars < 0:
        raise _invalid("max_words and max_chars must be zero or positive")
    if not max_words and not max_chars:
        return list(cues)
    result: list[Cue] = []
    for cue in cues:
        blocks = _blocks(cue.text.split(), max_words, max_chars)
        weights = [sum(len(word) for word in block) for block in blocks]
        total = sum(weights)
        span = cue.end - cue.start
        elapsed = 0
        for block, weight in zip(blocks, weights, strict=True):
            start = cue.start + _fraction(span, elapsed, total)
            elapsed += weight
            end = cue.start + _fraction(span, elapsed, total)
            result.append(Cue(start=start, end=end, text=" ".join(block)))
        if len(result) > MAX_CUES:
            raise _invalid(f"re-chunking produced more than {MAX_CUES} captions")
    return result


def _fraction(span: RationalTime, part: int, total: int) -> RationalTime:
    return RationalTime(span.numerator * part, span.denominator * total)


def snap(time: RationalTime, frame: RationalTime) -> RationalTime:
    """Round to the nearest whole frame."""
    frames = (time.numerator * frame.denominator * 2 + time.denominator * frame.numerator) // (
        2 * time.denominator * frame.numerator
    )
    return RationalTime(frames * frame.numerator, frame.denominator)


def fit_to_frames(
    cues: list[Cue], frame: RationalTime, min_duration: RationalTime | None
) -> list[Cue]:
    """Snap cue boundaries to frames, keep ≥1 frame, extend to ``min_duration``.

    Extension never runs into the next cue's start, so captions do not overlap.
    """
    snapped: list[Cue] = []
    for cue in cues:
        start = snap(cue.start, frame)
        end = max(snap(cue.end, frame), start + frame)
        snapped.append(Cue(start=start, end=end, text=cue.text))
    if min_duration is None:
        return snapped
    fitted: list[Cue] = []
    for index, cue in enumerate(snapped):
        end = cue.end
        if end - cue.start < min_duration:
            end = cue.start + min_duration
            if index + 1 < len(snapped):
                end = min(end, snapped[index + 1].start)
            end = max(end, cue.end)
        fitted.append(Cue(start=cue.start, end=end, text=cue.text))
    return fitted


# --- emission ----------------------------------------------------------------------


@dataclass(frozen=True)
class CaptionStyle:
    caption_format: str
    language: str
    placement: str
    font: str
    font_size: float
    font_color: str
    background_color: str
    bold: bool
    italic: bool
    lane: int
    role_name: str

    @property
    def role(self) -> str:
        role_name, format_code = CAPTION_FORMATS[self.caption_format]
        return f"{self.role_name or role_name}?captionFormat={format_code}.{self.language}"


def validate_style(style: CaptionStyle) -> CaptionStyle:
    if style.caption_format not in CAPTION_FORMATS:
        raise _invalid("caption_format must be one of: " + ", ".join(CAPTION_FORMATS))
    if not _LANGUAGE.match(style.language):
        raise _invalid(f"language must be a language tag such as en or pt-BR: {style.language!r}")
    if style.placement not in PLACEMENTS:
        raise _invalid("placement must be one of: " + ", ".join(PLACEMENTS))
    if style.caption_format != "itt" and style.placement != "bottom":
        raise _invalid("placement is only supported for itt captions")
    if style.font_size < 0:
        raise _invalid("font_size must be zero (default) or positive")
    if isinstance(style.lane, bool) or not isinstance(style.lane, int) or style.lane == 0:
        raise _invalid("lane must be a non-zero integer")
    if any(character in style.role_name for character in "?=."):
        raise _invalid("role_name must not contain '?', '=' or '.'")
    return style


@dataclass(frozen=True)
class PlacedCaption:
    element: ElementTree.Element
    cue: Cue
    parent: ElementTree.Element


def _style_attributes(style: CaptionStyle) -> dict[str, str]:
    attributes: dict[str, str] = {}
    if style.font:
        attributes["font"] = style.font
    if style.font_size:
        attributes["fontSize"] = composition.format_number(style.font_size)
    if style.font_color:
        attributes["fontColor"] = style.font_color
    if style.background_color:
        attributes["backgroundColor"] = style.background_color
    if style.bold:
        attributes["bold"] = "1"
    if style.italic:
        attributes["italic"] = "1"
    return attributes


def sequence_frame(root: ElementTree.Element) -> tuple[RationalTime, RationalTime]:
    """Return the primary sequence's (tcStart, frame duration)."""
    spine = composition.primary_spine(root)
    sequence = composition.parent_of(root, spine)
    tc_start = RationalTime.from_fcpxml((sequence.get("tcStart") if sequence is not None else None) or "0s")
    format_id = sequence.get("format") if sequence is not None else None
    fmt = next(
        (element for element in root.findall("resources/format") if element.get("id") == format_id),
        None,
    )
    frame = RationalTime.from_fcpxml((fmt.get("frameDuration") if fmt is not None else None) or "1/30s")
    return tc_start, frame


def place_captions(
    root: ElementTree.Element, cues: list[Cue], style: CaptionStyle
) -> list[PlacedCaption]:
    """Anchor one ``<caption>`` per cue; all lookups happen before any insertion."""
    tc_start, _ = sequence_frame(root)
    points = []
    for index, cue in enumerate(cues):
        try:
            points.append(composition.resolve_connection_point(root, tc_start + cue.start))
        except FCPMCPError as error:
            raise FCPMCPError(
                error.code, f"caption {index} at {cue.start.to_fcpxml()}: {error.message}"
            ) from error
    used = {value for element in root.iter() if (value := element.get("id"))}
    counter = 0
    attributes = _style_attributes(style)
    placed: list[PlacedCaption] = []
    for cue, point in zip(cues, points, strict=True):
        counter += 1
        while f"ts_cap{counter}" in used:
            counter += 1
        style_id = f"ts_cap{counter}"
        used.add(style_id)
        caption = ElementTree.Element("caption", {
            "lane": str(style.lane),
            "offset": point.local_offset.to_fcpxml(),
            "name": cue.text.replace("\n", " ")[:80],
            "duration": (cue.end - cue.start).to_fcpxml(),
            "role": style.role,
        })
        text_attributes = {"placement": style.placement} if style.caption_format == "itt" else {}
        text_el = ElementTree.SubElement(caption, "text", text_attributes)
        ElementTree.SubElement(text_el, "text-style", {"ref": style_id}).text = cue.text
        definition = ElementTree.SubElement(caption, "text-style-def", {"id": style_id})
        ElementTree.SubElement(definition, "text-style", attributes)
        composition.insert_in_dtd_order(point.parent, caption)
        placed.append(PlacedCaption(element=caption, cue=cue, parent=point.parent))
    return placed
