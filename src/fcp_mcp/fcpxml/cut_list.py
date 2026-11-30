"""Build an editable FCPXML project from source recordings and a cut list.

Cut list schema (JSON)::

    {
      "sources": {"<id>": "<absolute media path>", ...},
      "ranges": [
        {"source": "<id>", "start": <seconds | "FCPXML time">, "end": <...>,
         "name"?: str, "gain_db"?: number, "video_source"?: "<id>", "note"?: str,
         ...any other keys are ignored}
      ],
      "output"?: {"width": int, "height": int}
    }

Each range becomes one primary-storyline clip that references the original
source with ``start``/``duration``, so the cut stays editable in Final Cut.

Timing: range boundaries are snapped to the source frame grid (nearest
frame) and the clip duration to the sequence frame grid (at least one
frame); clips are contiguous on the storyline. Asset ``start`` is the
source's start timecode (``01:00:00:00`` at 30 fps → ``3600s``). An end up to
one frame past the source duration is clamped; anything further is an error.

Rotation: phone footage is often coded landscape with a display rotation
(``rotate`` tag or display-matrix side data). The asset format is written
with the displayed (rotated) width and height and no transform; Final Cut
reads the rotation from the media itself when it links it. Confirmed live in
Final Cut Pro (Creator Studio): a phone clip coded 1920x1080 with rotation 90
displays upright, filling a 1080x1920 sequence.

``video_source``: the clip takes its picture from another source at the same
source time (e.g. a second camera recorded with the same clock) and its
sound from ``source``. It is written as a ``<clip>`` containing
``<video ref=picture>`` with the sound anchored to it as ``<audio ref=source
lane="-1">``, the clip structure Final Cut uses for separate picture and sound
components. The sound's level (``gain_db``) is set on the clip.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote as url_quote
from xml.etree import ElementTree

from ..contracts import ErrorCode, FCPMCPError
from . import composition
from .time_utils import FRAME_DURATIONS, RationalTime

MAX_RANGES = 20000
MAX_SOURCES = 200
MAX_CUT_LIST_BYTES = 10 * 1024 * 1024
_NAME_KEYS = ("name", "id", "beat")
_AUDIO_RATES = {32000: "32k", 44100: "44.1k", 48000: "48k", 88200: "88.2k", 96000: "96k"}
_STILL_CODECS = frozenset({"png", "mjpeg", "bmp", "tiff", "webp", "gif", "heic", "hevc_image"})
_STILL_FORMATS = frozenset({"png_pipe", "image2", "jpeg_pipe", "tiff_pipe", "webp_pipe", "bmp_pipe"})
_TIMECODE = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})[:;.](\d{2,3})$")


def _invalid(message: str) -> FCPMCPError:
    return FCPMCPError(ErrorCode.INVALID_ARGUMENTS, message)


def _rational(value: Fraction) -> RationalTime:
    return RationalTime(value.numerator, value.denominator)


def _fraction(time: RationalTime) -> Fraction:
    return Fraction(time.numerator, time.denominator)


def frame_duration_from_rate(rate: str) -> Fraction:
    """``"30000/1001"`` (ffprobe rate) → frame duration, snapped to broadcast rates."""
    try:
        numerator, _, denominator = rate.partition("/")
        fps = Fraction(int(numerator), int(denominator or 1))
    except (ValueError, ZeroDivisionError) as error:
        raise _invalid(f"invalid frame rate: {rate!r}") from error
    if fps <= 0:
        raise _invalid(f"invalid frame rate: {rate!r}")
    for standard, duration in FRAME_DURATIONS.items():
        if abs(float(fps) - standard) < 0.01:
            return _fraction(duration)
    return 1 / fps


def parse_frame_rate(raw: str) -> Fraction:
    """Accept ``"29.97"``, ``"30"``, ``"30000/1001"`` or an FCPXML duration ``"1001/30000s"``."""
    text = raw.strip()
    if text.endswith("s"):
        try:
            duration = _fraction(RationalTime.from_fcpxml(text))
        except (ValueError, ZeroDivisionError) as error:
            raise _invalid(f"invalid frame_rate: {raw!r}") from error
        if duration <= 0:
            raise _invalid(f"invalid frame_rate: {raw!r}")
        return duration
    if "/" in text:
        return frame_duration_from_rate(text)
    try:
        fps = Fraction(text)
    except ValueError as error:
        raise _invalid(f"invalid frame_rate: {raw!r}") from error
    return frame_duration_from_rate(f"{fps.numerator}/{fps.denominator}")


# --- media --------------------------------------------------------------------------


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    duration: Fraction
    frame_duration: Fraction
    coded_width: int
    coded_height: int
    rotation: int
    timecode_start: Fraction
    has_video: bool
    has_audio: bool
    audio_channels: int
    audio_rate: int
    is_still: bool = False

    @property
    def width(self) -> int:
        return self.coded_height if self.rotation in (90, 270) else self.coded_width

    @property
    def height(self) -> int:
        return self.coded_width if self.rotation in (90, 270) else self.coded_height


def _rotation(stream: dict[str, Any]) -> int:
    for side_data in stream.get("side_data_list") or []:
        if "rotation" in side_data:
            try:
                return round(float(side_data["rotation"])) % 360
            except (TypeError, ValueError):
                continue
    try:
        return round(float((stream.get("tags") or {}).get("rotate", 0))) % 360
    except (TypeError, ValueError):
        return 0


def timecode_seconds(timecode: str, frame_duration: Fraction) -> Fraction:
    """SMPTE ``HH:MM:SS:FF`` (``;`` = drop frame) → seconds on the media clock."""
    match = _TIMECODE.match(timecode.strip())
    if match is None:
        return Fraction(0)
    hours, minutes, seconds, frames = (int(part) for part in match.groups())
    nominal = round(1 / frame_duration)
    total_minutes = hours * 60 + minutes
    frame_number = (total_minutes * 60 + seconds) * nominal + frames
    if ";" in timecode and nominal in (30, 60):
        drop = 2 if nominal == 30 else 4
        frame_number -= drop * (total_minutes - total_minutes // 10)
    return frame_number * frame_duration


def media_info_from_probe(path: Path, probe: dict[str, Any]) -> MediaInfo:
    streams = probe.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = probe.get("format") or {}
    is_still = video is not None and audio is None and (
        video.get("codec_name") in _STILL_CODECS or fmt.get("format_name") in _STILL_FORMATS
    )
    try:
        duration = (
            Fraction(0)
            if is_still
            else Fraction(str(fmt.get("duration") or (video or audio or {}).get("duration")))
        )
    except (TypeError, ValueError) as error:
        raise _invalid(f"{path.name}: media duration is unknown") from error
    if duration <= 0 and not is_still:
        raise _invalid(f"{path.name}: media duration is unknown")
    frame_duration = Fraction(1, 30)
    if video is not None:
        frame_duration = frame_duration_from_rate(
            video.get("r_frame_rate") or video.get("avg_frame_rate") or "30/1"
        )
    timecode = (
        ((video or {}).get("tags") or {}).get("timecode")
        or (fmt.get("tags") or {}).get("timecode")
        or ""
    )
    return MediaInfo(
        path=path,
        duration=duration,
        frame_duration=frame_duration,
        coded_width=int((video or {}).get("width") or 0),
        coded_height=int((video or {}).get("height") or 0),
        rotation=_rotation(video) if video is not None else 0,
        timecode_start=timecode_seconds(timecode, frame_duration) if timecode else Fraction(0),
        has_video=video is not None,
        has_audio=audio is not None,
        audio_channels=int((audio or {}).get("channels") or 0),
        audio_rate=int((audio or {}).get("sample_rate") or 0),
        is_still=is_still,
    )


# --- cut list ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CutRange:
    index: int
    source: str
    start: Fraction
    end: Fraction
    name: str
    gain_db: float | None
    video_source: str | None
    note: str


@dataclass(frozen=True)
class CutList:
    sources: dict[str, str]
    ranges: list[CutRange]
    output: tuple[int, int] | None


def _seconds(value: object, label: str) -> Fraction:
    if isinstance(value, bool):
        raise _invalid(f"{label} must be seconds or an FCPXML time")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise _invalid(f"{label} must be finite")
        return Fraction(str(value))
    if isinstance(value, str) and value.endswith("s"):
        try:
            return _fraction(RationalTime.from_fcpxml(value))
        except (ValueError, ZeroDivisionError) as error:
            raise _invalid(f"{label} is not a valid FCPXML time: {value!r}") from error
    raise _invalid(f"{label} must be seconds or an FCPXML time")


def _range_name(item: dict[str, Any], source: str, start: Fraction) -> str:
    for key in _NAME_KEYS:
        value = item.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    quote = item.get("quote")
    if isinstance(quote, str) and quote.strip():
        return quote.strip()[:40].rstrip()
    return f"{source} {float(start):.2f}s"


def _output(raw: object) -> tuple[int, int] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _invalid("output must be an object")
    width, height = raw.get("width"), raw.get("height")
    if width is None and height is None:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in (width, height)):
        raise _invalid("output width and height must be positive integers")
    return width, height


def parse_cut_list(raw: str) -> CutList:
    if len(raw.encode("utf-8")) > MAX_CUT_LIST_BYTES:
        raise _invalid(f"cut list exceeds {MAX_CUT_LIST_BYTES} bytes")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise _invalid(f"cut list must be valid JSON: {error.msg}") from error
    if not isinstance(data, dict):
        raise _invalid("cut list must be a JSON object")
    sources = data.get("sources")
    if not isinstance(sources, dict) or not sources:
        raise _invalid("cut list needs a non-empty sources object")
    if len(sources) > MAX_SOURCES:
        raise _invalid(f"more than {MAX_SOURCES} sources")
    if not all(isinstance(k, str) and isinstance(v, str) and v for k, v in sources.items()):
        raise _invalid("sources must map ids to media paths")
    ranges = data.get("ranges")
    if not isinstance(ranges, list) or not ranges:
        raise _invalid("cut list needs a non-empty ranges array")
    if len(ranges) > MAX_RANGES:
        raise _invalid(f"more than {MAX_RANGES} ranges")
    parsed: list[CutRange] = []
    for index, item in enumerate(ranges):
        label = f"ranges[{index}]"
        if not isinstance(item, dict):
            raise _invalid(f"{label} must be an object")
        source = item.get("source")
        if source not in sources:
            raise _invalid(f"{label}.source is not a key of sources: {source!r}")
        video_source = item.get("video_source")
        if video_source is not None and video_source not in sources:
            raise _invalid(f"{label}.video_source is not a key of sources: {video_source!r}")
        start = _seconds(item.get("start"), f"{label}.start")
        end = _seconds(item.get("end"), f"{label}.end")
        if start < 0 or end <= start:
            raise _invalid(f"{label}: need 0 <= start < end")
        gain = item.get("gain_db")
        if gain is not None and (
            isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain)
        ):
            raise _invalid(f"{label}.gain_db must be a number")
        note = item.get("note")
        parsed.append(
            CutRange(
                index=index,
                source=source,
                start=start,
                end=end,
                name=_range_name(item, source, start),
                gain_db=float(gain) if gain is not None else None,
                video_source=video_source if video_source != source else None,
                note=note.strip() if isinstance(note, str) else "",
            )
        )
    return CutList(sources=sources, ranges=parsed, output=_output(data.get("output")))


# --- assets ---------------------------------------------------------------------------


def append_asset(
    resources: ElementTree.Element,
    info: MediaInfo,
    next_id: Callable[[], str],
    audio_format_id: str,
) -> tuple[str, str]:
    """Append ``<format>`` (video/stills) and ``<asset>`` for ``info``; return their ids.

    Stills get a format without a frame duration and an asset duration of 0s,
    as Final Cut writes them. Audio-only assets reuse ``audio_format_id``.
    """
    format_id = audio_format_id
    if info.has_video:
        format_id = next_id()
        attributes = {
            "id": format_id,
            "name": "FFVideoFormatRateUndefined",
            "frameDuration": _time(info.frame_duration),
            "width": str(info.width),
            "height": str(info.height),
            "colorSpace": "1-1-1 (Rec. 709)",
        }
        if info.is_still:
            del attributes["frameDuration"]
        ElementTree.SubElement(resources, "format", attributes)
    asset_id = next_id()
    duration = Fraction(0) if info.is_still else _snap(info.duration, info.frame_duration)
    asset = ElementTree.SubElement(resources, "asset", {
        "id": asset_id,
        "name": info.path.stem,
        "start": _time(info.timecode_start),
        "duration": _time(duration),
        "hasVideo": "1" if info.has_video else "0",
        "hasAudio": "1" if info.has_audio else "0",
    })
    if format_id:
        asset.set("format", format_id)
    if info.has_video:
        asset.set("videoSources", "1")
    if info.has_audio:
        asset.set("audioSources", "1")
        asset.set("audioChannels", str(info.audio_channels or 2))
        if info.audio_rate in _AUDIO_RATES:
            asset.set("audioRate", _AUDIO_RATES[info.audio_rate])
    ElementTree.SubElement(asset, "media-rep", {
        "kind": "original-media", "src": file_url(info.path),
    })
    return asset_id, format_id


def find_asset(root: ElementTree.Element, path: Path) -> ElementTree.Element | None:
    """The existing asset whose original media is ``path``, if any."""
    url = file_url(path)
    for asset in root.findall("resources/asset"):
        sources = [asset.get("src")] + [rep.get("src") for rep in asset.findall("media-rep")]
        if url in sources:
            return asset
    return None


# --- document ------------------------------------------------------------------------


@dataclass(frozen=True)
class PlacedRange:
    range: CutRange
    element: ElementTree.Element
    offset: RationalTime
    start: RationalTime
    duration: RationalTime


@dataclass(frozen=True)
class CutListDocument:
    root: ElementTree.Element
    placed: list[PlacedRange]
    asset_ids: dict[str, str]
    sequence_frame: Fraction
    width: int
    height: int
    duration: RationalTime


def _time(value: Fraction) -> str:
    return _rational(value).to_fcpxml()


def _snap(value: Fraction, frame: Fraction) -> Fraction:
    return round(value / frame) * frame


def file_url(path: Path) -> str:
    return "file://" + url_quote(str(path), safe="/:@")


def _source_span(cut: CutRange, info: MediaInfo, label: str) -> tuple[Fraction, Fraction]:
    frame = info.frame_duration
    start = _snap(cut.start, frame)
    end = _snap(cut.end, frame)
    limit = _snap(info.duration, frame) if info.has_video else info.duration
    if end > limit:
        if end - limit > frame:
            raise _invalid(
                f"ranges[{cut.index}].end {float(cut.end):.3f}s is past the end of "
                f"{label} ({float(info.duration):.3f}s)"
            )
        end = limit
    if end <= start:
        end = start + frame
    return start, end


def build_document(
    cut_list: CutList,
    media: dict[str, MediaInfo],
    *,
    project_name: str,
    event_name: str,
    format_name: str,
    width: int,
    height: int,
    frame_duration: Fraction | None,
) -> CutListDocument:
    first = media[cut_list.ranges[0].source]
    sequence_frame = frame_duration or first.frame_duration
    out_width, out_height = (width, height) if width and height else (
        cut_list.output or (first.width, first.height)
    )
    if out_width <= 0 or out_height <= 0:
        raise _invalid("sequence width and height could not be determined")

    root = ElementTree.Element("fcpxml", {"version": "1.11"})
    resources = ElementTree.SubElement(root, "resources")
    counter = iter(range(1, 10**9))
    sequence_format = ElementTree.SubElement(resources, "format", {
        "id": f"r{next(counter)}",
        "name": format_name or "FFVideoFormatRateUndefined",
        "frameDuration": _time(sequence_frame),
        "width": str(out_width),
        "height": str(out_height),
        "colorSpace": "1-1-1 (Rec. 709)",
    })
    used_sources = {cut.source for cut in cut_list.ranges} | {
        cut.video_source for cut in cut_list.ranges if cut.video_source
    }
    asset_ids: dict[str, str] = {}
    asset_formats: dict[str, str] = {}
    for source_id in cut_list.sources:
        if source_id not in used_sources:
            continue
        info = media[source_id]
        asset_id, format_id = append_asset(
            resources, info, lambda: f"r{next(counter)}", sequence_format.get("id", "")
        )
        asset_ids[source_id] = asset_id
        asset_formats[source_id] = format_id

    event = ElementTree.SubElement(root, "event", {"name": event_name})
    project = ElementTree.SubElement(event, "project", {"name": project_name})
    sequence = ElementTree.SubElement(project, "sequence", {
        "format": sequence_format.get("id", ""),
        "duration": "0s",
        "tcStart": "0s",
        "tcFormat": "NDF",
        "audioLayout": "stereo",
        "audioRate": "48k",
    })
    spine = ElementTree.SubElement(sequence, "spine")

    offset = Fraction(0)
    placed: list[PlacedRange] = []
    for cut in cut_list.ranges:
        info = media[cut.source]
        start, end = _source_span(cut, info, cut_list.sources[cut.source])
        duration = max(_snap(end - start, sequence_frame), sequence_frame)
        local_start = info.timecode_start + start
        if cut.video_source:
            element = _split_clip(
                cut, media, asset_ids, asset_formats, offset, local_start, duration, start
            )
        else:
            element = ElementTree.Element("asset-clip", {
                "ref": asset_ids[cut.source],
                "name": cut.name,
                "offset": _time(offset),
                "start": _time(local_start),
                "duration": _time(duration),
                "format": asset_formats[cut.source],
                "tcFormat": "NDF",
            })
        if cut.note:
            note = ElementTree.Element("note")
            note.text = cut.note
            composition.insert_in_dtd_order(element, note)
        if cut.gain_db is not None:
            composition.insert_in_dtd_order(
                element,
                ElementTree.Element(
                    "adjust-volume", {"amount": f"{composition.format_number(cut.gain_db)}dB"}
                ),
            )
        spine.append(element)
        placed.append(
            PlacedRange(
                range=cut,
                element=element,
                offset=_rational(offset),
                start=_rational(local_start),
                duration=_rational(duration),
            )
        )
        offset += duration
    sequence.set("duration", _time(offset))
    return CutListDocument(
        root=root,
        placed=placed,
        asset_ids=asset_ids,
        sequence_frame=sequence_frame,
        width=out_width,
        height=out_height,
        duration=_rational(offset),
    )


def _split_clip(
    cut: CutRange,
    media: dict[str, MediaInfo],
    asset_ids: dict[str, str],
    asset_formats: dict[str, str],
    offset: Fraction,
    local_start: Fraction,
    duration: Fraction,
    source_start: Fraction,
) -> ElementTree.Element:
    picture_id = cut.video_source or cut.source
    picture = media[picture_id]
    if not picture.has_video:
        raise _invalid(f"ranges[{cut.index}].video_source has no video stream")
    if not media[cut.source].has_audio:
        raise _invalid(f"ranges[{cut.index}].source has no audio stream for video_source")
    picture_start = picture.timecode_start + _snap(source_start, picture.frame_duration)
    if source_start + duration > picture.duration + picture.frame_duration:
        raise _invalid(f"ranges[{cut.index}] runs past the end of its video_source")
    clip = ElementTree.Element("clip", {
        "name": cut.name,
        "offset": _time(offset),
        "start": _time(local_start),
        "duration": _time(duration),
        "format": asset_formats[picture_id],
        "tcFormat": "NDF",
    })
    video = ElementTree.SubElement(clip, "video", {
        "ref": asset_ids[picture_id],
        "offset": _time(local_start),
        "start": _time(picture_start),
        "duration": _time(duration),
    })
    # The sound is anchored to the picture, so its offset is in the picture's
    # local time (which begins at the picture's start).
    ElementTree.SubElement(video, "audio", {
        "ref": asset_ids[cut.source],
        "lane": "-1",
        "offset": _time(picture_start),
        "start": _time(local_start),
        "duration": _time(duration),
        "role": "dialogue",
    })
    return clip
