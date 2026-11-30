"""Validated composition operations shared by the single tools and the batch tool.

Each operation has two halves:

* ``parse_<op>(**arguments)`` validates JSON-RPC style arguments (the same
  names and defaults as the corresponding ``fcpxml_*`` tool, minus ``path``
  and ``output_path``) and returns a frozen spec. It never touches a document.
* ``apply_<op>(root, spec)`` performs every lookup first and only then
  mutates the in-memory FCPXML tree, returning what it changed so callers can
  verify and report it. A failed apply therefore leaves the tree unchanged.

``fcpxml_set_clip_transform`` and friends call one parse/apply pair and
commit; ``fcpxml_compose_batch`` parses every operation up front, applies them
in order to one tree, and commits once.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any
from xml.etree import ElementTree

from ..contracts import ErrorCode, FCPMCPError
from . import captions, composition, cut_list
from .time_utils import RationalTime

DEFAULT_TITLE_UID = (
    ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"
)
MAX_BATCH_OPERATIONS = 5000
MAX_BATCH_JSON_BYTES = 8 * 1024 * 1024


# --- argument validation ----------------------------------------------------


def parse_time(raw: object, label: str) -> RationalTime:
    if not isinstance(raw, str):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be a valid FCPXML time: {composition.show_value(raw)}",
        )
    try:
        return RationalTime.from_fcpxml(raw)
    except (ValueError, ZeroDivisionError) as error:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be a valid FCPXML time: {composition.show_value(raw)}",
        ) from error


def parse_positive_time(raw: object, label: str) -> RationalTime:
    parsed = parse_time(raw, label)
    if parsed.numerator <= 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be positive: {composition.show_value(raw)}",
        )
    return parsed


def finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be a finite number: {composition.show_value(value)}",
        )
    return float(value)


def _integer(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"{label} must be an integer: {composition.show_value(value)}")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"{label} must be a string")
    return value


def validate_lane(lane: object) -> int:
    if isinstance(lane, bool) or not isinstance(lane, int) or lane == 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "lane must be a non-zero integer (positive = above, negative = below)",
        )
    return lane


def _json_value(raw: object, label: str, expected: type) -> Any:
    """Accept a JSON string (single tools) or an already-decoded value (batch)."""
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw or ("{}" if expected is dict else "[]"))
        except json.JSONDecodeError as error:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"{label} must be valid JSON: {error.msg}",
            ) from error
    if not isinstance(value, expected):
        kind = "object" if expected is dict else "array"
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"{label} must be a JSON {kind}")
    return value


def parse_params(params_json: object) -> list[composition.ParamSpec]:
    return composition.parse_params(_json_value(params_json, "params_json", dict), "params_json")


def _pair(x: object, y: object, label: str) -> tuple[float, float]:
    return finite(x, f"{label}_x"), finite(y, f"{label}_y")


# --- specs -------------------------------------------------------------------


@dataclass(frozen=True)
class TransformSpec:
    clip_name: str
    position: tuple[float, float]
    scale: tuple[float, float]
    rotation: float
    anchor: tuple[float, float]
    occurrence: int


@dataclass(frozen=True)
class VideoEffectSpec:
    clip_name: str
    effect_name: str
    effect_uid: str
    params: list[composition.ParamSpec]
    occurrence: int


@dataclass(frozen=True)
class ConnectedSpec:
    """Placement shared by connected titles and generators."""

    timeline_offset: str
    offset: RationalTime
    duration: str
    lane: int
    anchor_clip_name: str
    anchor_occurrence: int
    params: list[composition.ParamSpec]
    position: tuple[float, float]
    role: str


@dataclass(frozen=True)
class TitleSpec:
    text: str
    title_name: str
    title_uid: str
    font: str
    font_size: float
    font_face: str
    font_color: str
    alignment: str
    placement: ConnectedSpec


@dataclass(frozen=True)
class GeneratorSpec:
    generator_name: str
    generator_uid: str
    scale: tuple[float, float]
    placement: ConnectedSpec


@dataclass(frozen=True)
class ParsedKeyframe:
    time: RationalTime
    spec: composition.KeyframeSpec


@dataclass(frozen=True)
class KeyframesSpec:
    clip_name: str
    param: str
    keyframes: list[ParsedKeyframe]
    occurrence: int


@dataclass(frozen=True)
class TransitionSpec:
    after_clip_name: str
    effect_name: str
    effect_uid: str
    duration: str
    span: RationalTime
    params: list[composition.ParamSpec]
    occurrence: int


# --- parsers (same argument names/defaults as the single tools) ---------------


def parse_set_clip_transform(
    clip_name: str,
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    rotation: float = 0.0,
    anchor_x: float = 0.0,
    anchor_y: float = 0.0,
    occurrence: int = 1,
) -> TransformSpec:
    return TransformSpec(
        clip_name=_text(clip_name, "clip_name"),
        position=_pair(position_x, position_y, "position"),
        scale=_pair(scale_x, scale_y, "scale"),
        rotation=finite(rotation, "rotation"),
        anchor=_pair(anchor_x, anchor_y, "anchor"),
        occurrence=_integer(occurrence, "occurrence"),
    )


def parse_add_video_effect(
    clip_name: str,
    effect_name: str,
    effect_uid: str,
    params_json: object = "{}",
    occurrence: int = 1,
) -> VideoEffectSpec:
    return VideoEffectSpec(
        clip_name=_text(clip_name, "clip_name"),
        effect_name=_text(effect_name, "effect_name"),
        effect_uid=_text(effect_uid, "effect_uid"),
        params=parse_params(params_json),
        occurrence=_integer(occurrence, "occurrence"),
    )


def _connected(
    *,
    timeline_offset: object,
    duration: object,
    lane: object,
    anchor_clip_name: object,
    anchor_occurrence: object,
    params_json: object,
    position_x: object,
    position_y: object,
    role: object,
) -> ConnectedSpec:
    parse_positive_time(duration, "duration")
    return ConnectedSpec(
        timeline_offset=_text(timeline_offset, "timeline_offset"),
        offset=parse_time(timeline_offset, "timeline_offset"),
        duration=_text(duration, "duration"),
        lane=validate_lane(lane),
        anchor_clip_name=_text(anchor_clip_name, "anchor_clip_name"),
        anchor_occurrence=_integer(anchor_occurrence, "anchor_occurrence"),
        params=parse_params(params_json),
        position=_pair(position_x, position_y, "position"),
        role=_text(role, "role"),
    )


def parse_add_connected_title(
    text: str,
    timeline_offset: str,
    duration: str,
    lane: int = 1,
    anchor_clip_name: str = "",
    title_name: str = "Basic Title",
    title_uid: str = DEFAULT_TITLE_UID,
    font: str = "Helvetica",
    font_size: float = 63.0,
    font_face: str = "Bold",
    font_color: str = "1 1 1 1",
    alignment: str = "center",
    position_x: float = 0.0,
    position_y: float = 0.0,
    params_json: object = "{}",
    role: str = "Titles",
    anchor_occurrence: int = 1,
) -> TitleSpec:
    placement = _connected(
        timeline_offset=timeline_offset, duration=duration, lane=lane,
        anchor_clip_name=anchor_clip_name, anchor_occurrence=anchor_occurrence,
        params_json=params_json, position_x=position_x, position_y=position_y, role=role,
    )
    size = finite(font_size, "font_size")
    if size <= 0:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "font_size must be positive")
    if alignment not in composition.TEXT_ALIGNMENTS:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "alignment must be one of: " + ", ".join(composition.TEXT_ALIGNMENTS),
        )
    return TitleSpec(
        text=_text(text, "text"),
        title_name=_text(title_name, "title_name"),
        title_uid=_text(title_uid, "title_uid"),
        font=_text(font, "font"),
        font_size=size,
        font_face=_text(font_face, "font_face"),
        font_color=_text(font_color, "font_color"),
        alignment=alignment,
        placement=placement,
    )


def parse_add_connected_generator(
    generator_name: str,
    generator_uid: str,
    timeline_offset: str,
    duration: str,
    lane: int = 1,
    anchor_clip_name: str = "",
    params_json: object = "{}",
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    role: str = "",
    anchor_occurrence: int = 1,
) -> GeneratorSpec:
    placement = _connected(
        timeline_offset=timeline_offset, duration=duration, lane=lane,
        anchor_clip_name=anchor_clip_name, anchor_occurrence=anchor_occurrence,
        params_json=params_json, position_x=position_x, position_y=position_y, role=role,
    )
    return GeneratorSpec(
        generator_name=_text(generator_name, "generator_name"),
        generator_uid=_text(generator_uid, "generator_uid"),
        scale=_pair(scale_x, scale_y, "scale"),
        placement=placement,
    )


def _choice(value: object, allowed: tuple[str, ...], label: str) -> str:
    if value not in allowed:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be one of: " + ", ".join(allowed),
        )
    return next(option for option in allowed if option == value)


def parse_keyframe_list(
    param: str,
    keyframes_json: object,
    value_parser: Callable[[object], str] | None = None,
) -> list[ParsedKeyframe]:
    raw = _json_value(keyframes_json, "keyframes_json", list)
    if not raw:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "keyframes_json must contain at least one keyframe",
        )
    parsed: list[ParsedKeyframe] = []
    previous: RationalTime | None = None
    for index, item in enumerate(raw):
        label = f"keyframes_json[{index}]"
        if not isinstance(item, dict) or "time" not in item or "value" not in item:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"{label} must be an object with time and value",
            )
        unknown = set(item) - {"time", "value", "interp", "curve"}
        if unknown:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"{label} has unknown fields: {', '.join(sorted(unknown))}",
            )
        if not isinstance(item["time"], str):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS, f"{label}.time must be an FCPXML time string"
            )
        time = parse_time(item["time"], f"{label}.time")
        if previous is not None and time <= previous:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                "keyframe times must be strictly increasing",
            )
        previous = time
        interp = _choice(
            item.get("interp", "linear"), composition.KEYFRAME_INTERPOLATIONS, f"{label}.interp"
        )
        curve = item.get("curve")
        if curve is not None:
            curve = _choice(curve, composition.KEYFRAME_CURVES, f"{label}.curve")
        parsed.append(
            ParsedKeyframe(
                time=time,
                spec=composition.KeyframeSpec(
                    time=item["time"],
                    value=(
                        value_parser(item["value"])
                        if value_parser is not None
                        else composition.parse_keyframe_value(param, item["value"])
                    ),
                    interp=interp,
                    curve=curve,
                ),
            )
        )
    return parsed


def parse_add_transform_keyframes(
    clip_name: str,
    param: str,
    keyframes_json: object,
    occurrence: int = 1,
) -> KeyframesSpec:
    chosen = _choice(param, composition.TRANSFORM_PARAMS, "param")
    return KeyframesSpec(
        clip_name=_text(clip_name, "clip_name"),
        param=chosen,
        keyframes=parse_keyframe_list(chosen, keyframes_json),
        occurrence=_integer(occurrence, "occurrence"),
    )


def parse_add_transition_template(
    after_clip_name: str,
    effect_name: str,
    effect_uid: str,
    duration: str = "30030/30000s",
    params_json: object = "{}",
    occurrence: int = 1,
) -> TransitionSpec:
    return TransitionSpec(
        after_clip_name=_text(after_clip_name, "after_clip_name"),
        effect_name=_text(effect_name, "effect_name"),
        effect_uid=_text(effect_uid, "effect_uid"),
        duration=_text(duration, "duration"),
        span=parse_positive_time(duration, "duration"),
        params=parse_params(params_json),
        occurrence=_integer(occurrence, "occurrence"),
    )


# --- apply ---------------------------------------------------------------------


@dataclass(frozen=True)
class AppliedTransform:
    clip: ElementTree.Element
    transform: ElementTree.Element
    previous: ElementTree.Element | None


def apply_set_clip_transform(root: ElementTree.Element, spec: TransformSpec) -> AppliedTransform:
    clip = composition.find_named_clip(root, spec.clip_name, occurrence=spec.occurrence)
    transform, previous = composition.set_transform(
        clip,
        position=spec.position,
        scale=spec.scale,
        rotation=spec.rotation,
        anchor=spec.anchor,
    )
    return AppliedTransform(clip=clip, transform=transform, previous=previous)


@dataclass(frozen=True)
class AppliedEffect:
    clip: ElementTree.Element
    effect: ElementTree.Element
    created: bool
    filter_video: ElementTree.Element


def apply_add_video_effect(root: ElementTree.Element, spec: VideoEffectSpec) -> AppliedEffect:
    clip = composition.find_named_clip(root, spec.clip_name, occurrence=spec.occurrence)
    effect, created = composition.ensure_effect_resource(root, spec.effect_name, spec.effect_uid)
    filter_video = composition.add_video_filter(
        clip, effect, name=spec.effect_name, params=spec.params
    )
    return AppliedEffect(clip=clip, effect=effect, created=created, filter_video=filter_video)


@dataclass(frozen=True)
class AppliedConnected:
    element: ElementTree.Element
    point: composition.ConnectionPoint
    parent_index: int
    effect: ElementTree.Element
    created: bool
    style_id: str = ""


def _optional_transform(
    element: ElementTree.Element,
    position: tuple[float, float],
    scale: tuple[float, float] = (1.0, 1.0),
) -> None:
    if position != (0.0, 0.0) or scale != (1.0, 1.0):
        composition.set_transform(
            element, position=position, scale=scale, rotation=0.0, anchor=(0.0, 0.0)
        )


def _place(
    root: ElementTree.Element,
    placement: ConnectedSpec,
    name: str,
    uid: str,
    build: Callable[[str], ElementTree.Element],
) -> AppliedConnected:
    point = composition.resolve_connection_point(
        root,
        placement.offset,
        anchor_clip_name=placement.anchor_clip_name,
        anchor_occurrence=placement.anchor_occurrence,
    )
    effect, created = composition.ensure_effect_resource(root, name, uid)
    element = build(effect.get("id", ""))
    element.set("offset", point.local_offset.to_fcpxml())
    composition.insert_in_dtd_order(point.parent, element)
    parent_index = list(composition.primary_spine(root)).index(point.parent)
    return AppliedConnected(
        element=element, point=point, parent_index=parent_index, effect=effect, created=created
    )


def _connected_element(tag: str, ref: str, name: str, placement: ConnectedSpec) -> ElementTree.Element:
    element = ElementTree.Element(tag, {
        "ref": ref,
        "lane": str(placement.lane),
        "name": name,
        "duration": placement.duration,
    })
    if placement.role:
        element.set("role", placement.role)
    composition.append_params(element, placement.params)
    return element


def apply_add_connected_title(root: ElementTree.Element, spec: TitleSpec) -> AppliedConnected:
    style_id = ""

    def build(ref: str) -> ElementTree.Element:
        nonlocal style_id
        title = _connected_element("title", ref, spec.text or spec.title_name, spec.placement)
        if spec.text:
            style_id = composition.unique_id(root, "ts")
            text_el = ElementTree.SubElement(title, "text")
            ElementTree.SubElement(text_el, "text-style", {"ref": style_id}).text = spec.text
            style_def = ElementTree.SubElement(title, "text-style-def", {"id": style_id})
            ElementTree.SubElement(style_def, "text-style", {
                "font": spec.font,
                "fontSize": composition.format_number(spec.font_size),
                "fontFace": spec.font_face,
                "fontColor": spec.font_color,
                "alignment": spec.alignment,
            })
        _optional_transform(title, spec.placement.position)
        return title

    applied = _place(root, spec.placement, spec.title_name, spec.title_uid, build)
    return AppliedConnected(
        element=applied.element, point=applied.point, parent_index=applied.parent_index,
        effect=applied.effect, created=applied.created, style_id=style_id,
    )


def apply_add_connected_generator(
    root: ElementTree.Element, spec: GeneratorSpec
) -> AppliedConnected:
    def build(ref: str) -> ElementTree.Element:
        video = _connected_element("video", ref, spec.generator_name, spec.placement)
        _optional_transform(video, spec.placement.position, spec.scale)
        return video

    return _place(root, spec.placement, spec.generator_name, spec.generator_uid, build)


@dataclass(frozen=True)
class AppliedKeyframes:
    clip: ElementTree.Element
    transform_created: bool
    replaced: bool


def check_keyframe_range(clip: ElementTree.Element, keyframes: list[ParsedKeyframe]) -> None:
    start = RationalTime.from_fcpxml(clip.get("start") or "0s")
    end = start + RationalTime.from_fcpxml(clip.get("duration") or "0s")
    for index, keyframe in enumerate(keyframes):
        if not start <= keyframe.time <= end:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"keyframes_json[{index}].time {keyframe.spec.time} is outside the clip's "
                f"local range {start.to_fcpxml()}..{end.to_fcpxml()} (times are clip-local: "
                "the clip's first frame is its start attribute)",
            )


def apply_add_transform_keyframes(
    root: ElementTree.Element, spec: KeyframesSpec
) -> AppliedKeyframes:
    clip = composition.find_named_clip(root, spec.clip_name, occurrence=spec.occurrence)
    check_keyframe_range(clip, spec.keyframes)
    transform, transform_created = composition.ensure_transform(clip)
    _, replaced = composition.set_keyframed_param(
        transform, spec.param, [keyframe.spec for keyframe in spec.keyframes]
    )
    return AppliedKeyframes(clip=clip, transform_created=transform_created, replaced=replaced)


@dataclass(frozen=True)
class AppliedTransition:
    clip: ElementTree.Element
    placement: composition.TransitionPlacement
    transition: ElementTree.Element
    effect: ElementTree.Element
    created: bool


def apply_add_transition_template(
    root: ElementTree.Element, spec: TransitionSpec
) -> AppliedTransition:
    clip = composition.find_named_clip(
        root,
        spec.after_clip_name,
        occurrence=spec.occurrence,
        supported=composition.ANCHOR_PARENT_TAGS,
    )
    spine = composition.parent_of(root, clip)
    if spine is None or spine.tag != "spine":
        raise FCPMCPError(
            ErrorCode.UNSUPPORTED_CONTRACT,
            f"Clip '{spec.after_clip_name}' is not on a storyline spine",
        )
    placement = composition.place_transition(clip, spine, spec.span)
    effect, created = composition.ensure_effect_resource(root, spec.effect_name, spec.effect_uid)
    transition = composition.build_transition(
        placement, effect, name=spec.effect_name, duration=spec.duration, params=spec.params
    )
    return AppliedTransition(
        clip=clip, placement=placement, transition=transition, effect=effect, created=created
    )


# --- captions -----------------------------------------------------------------


@dataclass(frozen=True)
class CaptionsSpec:
    cues: list[captions.Cue]
    style: captions.CaptionStyle
    max_words: int
    max_chars: int
    min_duration: RationalTime | None


def captions_spec(
    cues: list[captions.Cue],
    caption_format: str = "itt",
    language: str = "pt-BR",
    max_words: int = 0,
    max_chars: int = 0,
    min_duration: str = "",
    placement: str = "bottom",
    font: str = "",
    font_size: float = 0.0,
    font_color: str = "",
    background_color: str = "",
    bold: bool = False,
    italic: bool = False,
    lane: int = 1,
    role_name: str = "",
) -> CaptionsSpec:
    for label, flag in (("bold", bold), ("italic", italic)):
        if not isinstance(flag, bool):
            raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"{label} must be a boolean")
    style = captions.validate_style(
        captions.CaptionStyle(
            caption_format=_text(caption_format, "caption_format"),
            language=_text(language, "language"),
            placement=_text(placement, "placement"),
            font=_text(font, "font"),
            font_size=finite(font_size, "font_size"),
            font_color=_text(font_color, "font_color"),
            background_color=_text(background_color, "background_color"),
            bold=bold,
            italic=italic,
            lane=_integer(lane, "lane"),
            role_name=_text(role_name, "role_name"),
        )
    )
    words, chars = _integer(max_words, "max_words"), _integer(max_chars, "max_chars")
    if words < 0 or chars < 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS, "max_words and max_chars must be zero or positive"
        )
    minimum = parse_positive_time(min_duration, "min_duration") if min_duration else None
    return CaptionsSpec(
        cues=cues, style=style, max_words=words, max_chars=chars, min_duration=minimum
    )


def parse_add_captions(cues_json: object, **options: Any) -> CaptionsSpec:
    """Batch form: cues are inline (``cues_json``); files go through the single tool."""
    return captions_spec(captions.parse_cues_json(cues_json), **options)


@dataclass(frozen=True)
class AppliedCaptions:
    placed: list[captions.PlacedCaption]
    source_cue_count: int


def apply_add_captions(root: ElementTree.Element, spec: CaptionsSpec) -> AppliedCaptions:
    _, frame = captions.sequence_frame(root)
    chunks = captions.rechunk(spec.cues, max_words=spec.max_words, max_chars=spec.max_chars)
    fitted = captions.fit_to_frames(chunks, frame, spec.min_duration)
    placed = captions.place_captions(root, fitted, spec.style)
    return AppliedCaptions(placed=placed, source_cue_count=len(spec.cues))


# --- media, volume, crop, blend, effect parameters ------------------------------

AUDIO_TARGET_TAGS = frozenset({"asset-clip", "clip", "ref-clip", "sync-clip", "mc-clip", "audio"})
CROP_MODES = ("trim", "crop")


@dataclass(frozen=True)
class ConnectedClipSpec:
    media: cut_list.MediaInfo
    source_start: RationalTime
    name: str
    scale: tuple[float, float]
    gain_db: float | None
    placement: ConnectedSpec


def parse_add_connected_clip(
    media_path: str,
    timeline_offset: str,
    duration: str,
    media_resolver: Callable[[str], cut_list.MediaInfo],
    source_start: str = "0s",
    lane: int = 1,
    anchor_clip_name: str = "",
    name: str = "",
    role: str = "",
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    gain_db: float | None = None,
) -> ConnectedClipSpec:
    placement = _connected(
        timeline_offset=timeline_offset, duration=duration, lane=lane,
        anchor_clip_name=anchor_clip_name, anchor_occurrence=1, params_json="{}",
        position_x=position_x, position_y=position_y, role=role,
    )
    start = parse_time(source_start, "source_start")
    if start.numerator < 0:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "source_start must not be negative")
    media = media_resolver(_text(media_path, "media_path"))
    length = RationalTime.from_fcpxml(placement.duration)
    end = Fraction(start.numerator, start.denominator) + Fraction(
        length.numerator, length.denominator
    )
    if not media.is_still and end > media.duration + media.frame_duration:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"source_start + duration runs past the end of {media.path.name}",
        )
    return ConnectedClipSpec(
        media=media,
        source_start=start,
        name=_text(name, "name") or media.path.stem,
        scale=_pair(scale_x, scale_y, "scale"),
        gain_db=None if gain_db is None else finite(gain_db, "gain_db"),
        placement=placement,
    )


@dataclass(frozen=True)
class AppliedConnectedClip:
    element: ElementTree.Element
    point: composition.ConnectionPoint
    asset_id: str
    created: bool


def apply_add_connected_clip(
    root: ElementTree.Element, spec: ConnectedClipSpec
) -> AppliedConnectedClip:
    placement = spec.placement
    point = composition.resolve_connection_point(
        root, placement.offset, anchor_clip_name=placement.anchor_clip_name
    )
    resources = root.find("resources")
    if resources is None:
        raise FCPMCPError(ErrorCode.TARGET_NOT_FOUND, "FCPXML resources element not found")
    info = spec.media
    existing = cut_list.find_asset(root, info.path)
    created = existing is None
    if existing is None:
        asset_id, format_id = cut_list.append_asset(
            resources, info, lambda: composition.unique_id(root, "r"), ""
        )
    else:
        asset_id, format_id = existing.get("id", ""), existing.get("format", "")
    timecode = RationalTime(info.timecode_start.numerator, info.timecode_start.denominator)
    tag = "video" if info.is_still else "asset-clip"
    attributes = {
        "ref": asset_id,
        "lane": str(placement.lane),
        "offset": point.local_offset.to_fcpxml(),
        "name": spec.name,
        "start": (timecode + spec.source_start).to_fcpxml(),
        "duration": placement.duration,
    }
    if tag == "asset-clip" and format_id and info.has_video:
        attributes["format"] = format_id
    if placement.role:
        role_attribute = "role" if tag == "video" else (
            "videoRole" if info.has_video else "audioRole"
        )
        attributes[role_attribute] = placement.role
    element = ElementTree.Element(tag, attributes)
    if info.has_video:
        _optional_transform(element, placement.position, spec.scale)
    if spec.gain_db is not None and tag == "asset-clip" and info.has_audio:
        composition.insert_in_dtd_order(
            element,
            ElementTree.Element(
                "adjust-volume", {"amount": f"{composition.format_number(spec.gain_db)}dB"}
            ),
        )
    composition.insert_in_dtd_order(point.parent, element)
    return AppliedConnectedClip(element=element, point=point, asset_id=asset_id, created=created)


def _as_float(value: object) -> float:
    """Convert a JSON number or numeric string to float, rejecting booleans."""
    if isinstance(value, bool):
        raise TypeError("boolean is not a number")
    if isinstance(value, (int, float, str)):
        return float(value)
    raise TypeError(f"not a number: {type(value).__name__}")


def _decibels(value: object) -> str:
    if isinstance(value, str) and value.strip().endswith("dB"):
        value = value.strip()[:-2]
    try:
        number = _as_float(value)
    except (TypeError, ValueError) as error:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"volume must be in dB: {composition.show_value(value)}") from error
    return f"{composition.format_number(finite(number, 'volume'))}dB"


def _opacity(value: object) -> str:
    try:
        number = finite(_as_float(value), "opacity")
    except (TypeError, ValueError) as error:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"opacity must be 0-1: {composition.show_value(value)}") from error
    if not 0 <= number <= 1:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"opacity must be 0-1: {composition.show_value(value)}")
    return composition.format_number(number)


def _param_value(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "keyframe value must be a string or number")
    return value if isinstance(value, str) else composition.format_number(float(value))


def _animated(name: str, keyframes: list[ParsedKeyframe], key: str = "") -> ElementTree.Element:
    attributes = {"name": name}
    if key:
        attributes["key"] = key
    param = ElementTree.Element("param", attributes)
    animation = ElementTree.SubElement(param, "keyframeAnimation")
    for keyframe in keyframes:
        item = {"time": keyframe.spec.time, "value": keyframe.spec.value}
        if keyframe.spec.interp != "linear":
            item["interp"] = keyframe.spec.interp
        if keyframe.spec.curve is not None:
            item["curve"] = keyframe.spec.curve
        ElementTree.SubElement(animation, "keyframe", item)
    return param


def _replace_adjustment(clip: ElementTree.Element, element: ElementTree.Element) -> bool:
    previous = clip.find(element.tag)
    if previous is None:
        composition.insert_in_dtd_order(clip, element)
        return False
    index = list(clip).index(previous)
    clip.remove(previous)
    clip.insert(index, element)
    return True


@dataclass(frozen=True)
class AdjustmentSpec:
    clip_name: str
    occurrence: int
    attributes: dict[str, str]
    keyframes: list[ParsedKeyframe]
    supported: frozenset[str]


@dataclass(frozen=True)
class AppliedAdjustment:
    clip: ElementTree.Element
    element: ElementTree.Element
    replaced: bool


def _adjustment(
    root: ElementTree.Element, spec: AdjustmentSpec, tag: str, param: str
) -> AppliedAdjustment:
    clip = composition.find_named_clip(
        root, spec.clip_name, occurrence=spec.occurrence, supported=spec.supported
    )
    if spec.keyframes:
        check_keyframe_range(clip, spec.keyframes)
    element = ElementTree.Element(tag, spec.attributes)
    if spec.keyframes:
        element.append(_animated(param, spec.keyframes))
    return AppliedAdjustment(clip=clip, element=element, replaced=_replace_adjustment(clip, element))


def _optional_keyframes(
    keyframes_json: object, parser: Callable[[object], str]
) -> list[ParsedKeyframe]:
    if keyframes_json in ("", None, [], "[]"):
        return []
    return parse_keyframe_list("amount", keyframes_json, parser)


def parse_set_clip_volume(
    clip_name: str, gain_db: float = 0.0, keyframes_json: object = "", occurrence: int = 1
) -> AdjustmentSpec:
    return AdjustmentSpec(
        clip_name=_text(clip_name, "clip_name"),
        occurrence=_integer(occurrence, "occurrence"),
        attributes={"amount": _decibels(finite(gain_db, "gain_db"))},
        keyframes=_optional_keyframes(keyframes_json, _decibels),
        supported=AUDIO_TARGET_TAGS,
    )


def apply_set_clip_volume(root: ElementTree.Element, spec: AdjustmentSpec) -> AppliedAdjustment:
    return _adjustment(root, spec, "adjust-volume", "amount")


def parse_set_clip_blend(
    clip_name: str,
    opacity: float = 1.0,
    blend_mode: str = "",
    opacity_keyframes_json: object = "",
    occurrence: int = 1,
) -> AdjustmentSpec:
    attributes = {"amount": _opacity(opacity)}
    if _text(blend_mode, "blend_mode"):
        attributes["mode"] = blend_mode
    return AdjustmentSpec(
        clip_name=_text(clip_name, "clip_name"),
        occurrence=_integer(occurrence, "occurrence"),
        attributes=attributes,
        keyframes=_optional_keyframes(opacity_keyframes_json, _opacity),
        supported=composition.VISUAL_CLIP_TAGS,
    )


def apply_set_clip_blend(root: ElementTree.Element, spec: AdjustmentSpec) -> AppliedAdjustment:
    return _adjustment(root, spec, "adjust-blend", "amount")


@dataclass(frozen=True)
class CropSpec:
    clip_name: str
    occurrence: int
    mode: str
    rect: dict[str, str]


def parse_set_clip_crop(
    clip_name: str,
    left: float = 0.0,
    right: float = 0.0,
    top: float = 0.0,
    bottom: float = 0.0,
    mode: str = "trim",
    occurrence: int = 1,
) -> CropSpec:
    rect = {}
    for label, value in (("left", left), ("top", top), ("right", right), ("bottom", bottom)):
        number = finite(value, label)
        if number < 0:
            raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"{label} must not be negative")
        rect[label] = composition.format_number(number)
    return CropSpec(
        clip_name=_text(clip_name, "clip_name"),
        occurrence=_integer(occurrence, "occurrence"),
        mode=_choice(mode, CROP_MODES, "mode"),
        rect=rect,
    )


def apply_set_clip_crop(root: ElementTree.Element, spec: CropSpec) -> AppliedAdjustment:
    clip = composition.find_named_clip(root, spec.clip_name, occurrence=spec.occurrence)
    element = ElementTree.Element("adjust-crop", {"mode": spec.mode})
    ElementTree.SubElement(element, f"{spec.mode}-rect", spec.rect)
    return AppliedAdjustment(clip=clip, element=element, replaced=_replace_adjustment(clip, element))


@dataclass(frozen=True)
class EffectParamSpec:
    clip_name: str
    occurrence: int
    effect: str
    effect_occurrence: int
    param_key: str
    param_name: str
    keyframes: list[ParsedKeyframe]


def parse_add_effect_param_keyframes(
    clip_name: str,
    effect: str,
    param_key: str,
    keyframes_json: object,
    param_name: str = "",
    effect_occurrence: int = 1,
    occurrence: int = 1,
) -> EffectParamSpec:
    if not _text(effect, "effect").strip() or not _text(param_key, "param_key").strip():
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "effect and param_key are required")
    return EffectParamSpec(
        clip_name=_text(clip_name, "clip_name"),
        occurrence=_integer(occurrence, "occurrence"),
        effect=effect,
        effect_occurrence=_integer(effect_occurrence, "effect_occurrence"),
        param_key=param_key,
        param_name=_text(param_name, "param_name") or param_key,
        keyframes=parse_keyframe_list(param_key, keyframes_json, _param_value),
    )


@dataclass(frozen=True)
class AppliedEffectParam:
    clip: ElementTree.Element
    filter_video: ElementTree.Element
    replaced: bool


def apply_add_effect_param_keyframes(
    root: ElementTree.Element, spec: EffectParamSpec
) -> AppliedEffectParam:
    clip = composition.find_named_clip(root, spec.clip_name, occurrence=spec.occurrence)
    check_keyframe_range(clip, spec.keyframes)
    refs = {
        effect.get("id")
        for effect in root.findall("resources/effect")
        if spec.effect in (effect.get("uid"), effect.get("name"))
    }
    filters = [
        item for item in clip.findall("filter-video")
        if item.get("name") == spec.effect or item.get("ref") in refs
    ]
    if len(filters) < spec.effect_occurrence or spec.effect_occurrence < 1:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Effect '{spec.effect}' occurrence {spec.effect_occurrence} not found on "
            f"'{spec.clip_name}'",
        )
    filter_video = filters[spec.effect_occurrence - 1]
    param = _animated(spec.param_name, spec.keyframes, spec.param_key)
    existing = next(
        (item for item in filter_video.findall("param") if item.get("key") == spec.param_key),
        None,
    )
    if existing is None:
        filter_video.append(param)
        return AppliedEffectParam(clip=clip, filter_video=filter_video, replaced=False)
    index = list(filter_video).index(existing)
    filter_video.remove(existing)
    filter_video.insert(index, param)
    return AppliedEffectParam(clip=clip, filter_video=filter_video, replaced=True)


# --- batch -------------------------------------------------------------------


@dataclass(frozen=True)
class OperationKind:
    parse: Callable[..., Any]
    apply: Callable[[ElementTree.Element, Any], Any]
    needs_media: bool = False


OPERATIONS: Mapping[str, OperationKind] = {
    "set_clip_transform": OperationKind(parse_set_clip_transform, apply_set_clip_transform),
    "add_video_effect": OperationKind(parse_add_video_effect, apply_add_video_effect),
    "add_connected_title": OperationKind(parse_add_connected_title, apply_add_connected_title),
    "add_connected_generator": OperationKind(
        parse_add_connected_generator, apply_add_connected_generator
    ),
    "add_transform_keyframes": OperationKind(
        parse_add_transform_keyframes, apply_add_transform_keyframes
    ),
    "add_transition_template": OperationKind(
        parse_add_transition_template, apply_add_transition_template
    ),
    "add_captions": OperationKind(parse_add_captions, apply_add_captions),
    "add_connected_clip": OperationKind(
        parse_add_connected_clip, apply_add_connected_clip, needs_media=True
    ),
    "set_clip_volume": OperationKind(parse_set_clip_volume, apply_set_clip_volume),
    "set_clip_crop": OperationKind(parse_set_clip_crop, apply_set_clip_crop),
    "set_clip_blend": OperationKind(parse_set_clip_blend, apply_set_clip_blend),
    "add_effect_param_keyframes": OperationKind(
        parse_add_effect_param_keyframes, apply_add_effect_param_keyframes
    ),
}


@dataclass(frozen=True)
class BatchOperation:
    index: int
    op: str
    spec: Any


@dataclass
class BatchFailure:
    index: int
    op: str
    code: str
    message: str


class BatchOperationError(FCPMCPError):
    """An operation of a batch failed; carries its index and kind."""

    def __init__(self, index: int, op: str, error: FCPMCPError):
        super().__init__(
            error.code,
            f"operation {index} ({op}) failed: {error.message}",
            {"operation_index": index, "op": op, "code": error.code.value, **error.details},
        )
        self.index = index
        self.op = op
        self.cause = error


def parse_operations(
    operations_json: str,
    media_resolver: Callable[[str], cut_list.MediaInfo] | None = None,
) -> list[BatchOperation]:
    """Validate the whole batch before any document is opened."""
    if not isinstance(operations_json, str):
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "operations_json must be a JSON string")
    if len(operations_json.encode("utf-8")) > MAX_BATCH_JSON_BYTES:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"operations_json exceeds {MAX_BATCH_JSON_BYTES} bytes",
        )
    raw = _json_value(operations_json, "operations_json", list)
    if not raw:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "operations_json must not be empty")
    if len(raw) > MAX_BATCH_OPERATIONS:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"operations_json has {len(raw)} operations; the limit is {MAX_BATCH_OPERATIONS}",
        )
    parsed: list[BatchOperation] = []
    for index, item in enumerate(raw):
        op = item.get("op") if isinstance(item, dict) else None
        kind = OPERATIONS.get(op) if isinstance(op, str) else None
        if kind is None:
            raise BatchOperationError(
                index,
                op if isinstance(op, str) else "?",
                FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    "each operation needs \"op\": one of " + ", ".join(OPERATIONS),
                ),
            )
        arguments = {key: value for key, value in item.items() if key != "op"}
        try:
            if kind.needs_media:
                if media_resolver is None:
                    raise FCPMCPError(ErrorCode.UNSUPPORTED_CONTRACT, f"{op} needs media access")
                arguments["media_resolver"] = media_resolver
            spec = kind.parse(**arguments)
        except FCPMCPError as error:
            raise BatchOperationError(index, op, error) from error
        except TypeError as error:
            raise BatchOperationError(
                index,
                op,
                FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"invalid arguments: {error}"),
            ) from error
        parsed.append(BatchOperation(index=index, op=op, spec=spec))
    return parsed


@dataclass
class BatchOutcome:
    applied: list[tuple[BatchOperation, Any]] = field(default_factory=list)
    failures: list[BatchFailure] = field(default_factory=list)


def apply_operations(
    root: ElementTree.Element,
    operations: list[BatchOperation],
    *,
    stop_on_error: bool = True,
) -> BatchOutcome:
    """Apply operations in order; each sees the results of the previous ones."""
    outcome = BatchOutcome()
    for operation in operations:
        try:
            result = OPERATIONS[operation.op].apply(root, operation.spec)
        except FCPMCPError as error:
            if stop_on_error:
                raise BatchOperationError(operation.index, operation.op, error) from error
            outcome.failures.append(
                BatchFailure(operation.index, operation.op, error.code.value, error.message)
            )
            continue
        outcome.applied.append((operation, result))
    return outcome
