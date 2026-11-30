"""FCP-MCP Server — Final Cut Pro MCP Server.

The most capable FCP MCP server: FCPXML engine + live FCP control + media analysis.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass
from itertools import pairwise
from math import isfinite
from pathlib import Path
from typing import Any
from urllib.parse import unquote as url_unquote

from typing_extensions import Self

from .automation import osascript as automation
from .config import RuntimeConfig
from .contracts import DoctorReport, ErrorCode, FCPMCPError
from .diagnostics import collect_doctor
from .fcp_control.import_bridge import ImportBridge
from .fcpxml import captions, compose_ops, composition, cut_list
from .fcpxml.analysis import (
    analyze_pacing,
    analyze_timeline_stats,
    detect_duplicates,
    detect_flash_frames,
    detect_gaps,
)
from .fcpxml.diff import diff_files
from .fcpxml.generator import FCPXMLGenerator
from .fcpxml.models import FCPXMLDocument
from .fcpxml.parser import FCPXMLParser
from .fcpxml.puppet import (
    Keyframe,
    PartAnimation,
    PuppetPart,
    PuppetRig,
    PuppetSceneBuilder,
    preset_bounce,
    preset_idle,
    preset_talk,
    preset_walk,
    preset_wave,
    rig_from_json,
    standard_humanoid_rig,
)
from .fcpxml.time_utils import RationalTime
from .fcpxml.transaction import (
    FCPXMLTransactionReceipt,
    commit_fcpxml,
    commit_fcpxml_bytes,
)
from .fcpxml.validator import FCPXMLValidator
from .fcpxml.writer import FCPXMLModifier, assigned_role
from .mcp_boundary import FCPFastMCP, build_mcp_server  # noqa: F401
from .profiles import Profile, ToolClass
from .registry import PromptRegistry, ResourceRegistry, ToolRegistry
from .result_models.common import ArtifactReference, ToolOutcome
from .result_models.fcpxml import (
    AppliedEffectRecord,
    AudioLevelCheckResult,
    AudioLevelObservationRecord,
    CaptionRecord,
    CaptionsMutationResult,
    CleanupMutationResult,
    ClipAdjustmentMutationResult,
    ClipBatchMutationResult,
    ClipFieldMutationRecord,
    ClipListResult,
    ClipMutationRecord,
    ClipMutationResult,
    ClipRecord,
    ClipTransformMutationResult,
    ClipTransformRecord,
    ComposeBatchResult,
    ComposeFailureRecord,
    ComposeOperationRecord,
    ConnectedElementMutationResult,
    ConnectedElementRecord,
    ConnectedMediaMutationResult,
    CutListClipRecord,
    CutListProjectResult,
    CutListSourceRecord,
    DiffChangeRecord,
    DiffCountsRecord,
    DuplicateDetectionResult,
    DurationCheckResult,
    EDLImportResult,
    EffectInventoryResult,
    EffectParameterRecord,
    ExportResult,
    FCPXMLDiffResult,
    FCPXMLGenerationResult,
    FCPXMLMutationResult,
    FCPXMLSummaryResult,
    FCPXMLValidationResult,
    FlashFrameDetectionResult,
    FrameRateCheckResult,
    FrameRateFormatRecord,
    FrameRateMismatchRecord,
    GapDetectionResult,
    InstalledEffectListResult,
    KeywordMutationRecord,
    KeywordMutationResult,
    KeywordRecord,
    MarkerBatchMutationResult,
    MarkerListResult,
    MarkerMutationRecord,
    MarkerMutationResult,
    MarkerRecord,
    MediaLinkCheckResult,
    MotionTemplateInspectionResult,
    MotionTemplateListResult,
    MotionTemplateParameterRecord,
    MotionTemplatePluginRecord,
    MotionTemplateRecord,
    MotionTemplateSearchResult,
    MotionTemplateTextLayerRecord,
    PacingAnalysisResult,
    PacingHistogram,
    PacingRecord,
    ProjectDiffRecord,
    QCReportResult,
    RoleBatchMutationResult,
    RoleListResult,
    RoleMutationRecord,
    RoleMutationResult,
    RoleRuleRecord,
    SafeZoneCheckResult,
    SafeZoneObservationRecord,
    ShareDestinationListResult,
    SubtitleImportResult,
    TemplateListResult,
    TemplateParamRecord,
    TemplateSaveResult,
    TimelineElementMutationRecord,
    TimelineElementMutationResult,
    TimelineStatsResult,
    TransactionReceiptResult,
    TransformAnimationRecord,
    TransformKeyframeMutationResult,
    TransformKeyframeRecord,
    TransitionBatchMutationResult,
    TransitionMutationRecord,
    TransitionMutationResult,
    TransitionTemplateMutationResult,
    TransitionTemplateRecord,
    UnsupportedToolResult,
    VideoEffectMutationResult,
    VideoEffectRecord,
)
from .result_models.import_bridge import ImportBridgeResult, PreparedImportResult
from .result_models.live import (
    CollectionParentFilter,
    CompressorCLIInformationRecord,
    CompressorCommandResult,
    CompressorCustomSettingRecord,
    CompressorSettingsResult,
    CompressorSubmissionRequest,
    CompressorSubmissionResult,
    EmptyActionRequest,
    EventRecord,
    FCPAppStateResult,
    FCPCollectionResult,
    FCPExportXMLResult,
    FCPImportXMLRequest,
    FCPImportXMLResult,
    FCPKeyboardShortcutRequest,
    FCPKeyboardShortcutResult,
    FCPMenuCommandRequest,
    FCPMenuCommandResult,
    FCPNavigateRequest,
    FCPNavigateResult,
    FCPOpenLibraryRequest,
    FCPOpenLibraryResult,
    FCPPlaybackRequest,
    FCPPlaybackResult,
    FCPRedoResult,
    FCPRunningResult,
    FCPSelectToolRequest,
    FCPSelectToolResult,
    FCPShareRequest,
    FCPShareResult,
    FCPTimelineInfoResult,
    FCPTimeObservation,
    FCPUndoResult,
    LibraryRecord,
    ProjectRecord,
    VerificationStatus,
    parse_compressor_job_identifier,
)
from .result_models.media import (
    AudioStreamRecord,
    BeatCadenceRecord,
    BeatDetectionResult,
    BeatRecord,
    LoudnessResult,
    MediaArtifactListResult,
    MediaArtifactResult,
    MediaInfoResult,
    ParserWarningRecord,
    SceneChangeRecord,
    SceneDetectionResult,
    SilenceDetectionResult,
    SilenceRangeRecord,
    StreamListResult,
    StreamRecord,
    SubtitleStreamRecord,
    UnsupportedStreamRecord,
    VideoStreamRecord,
)
from .result_models.puppet import (
    PuppetAnimationRecord,
    PuppetBuildResult,
    PuppetKeyframeRecord,
    PuppetMultiSceneResult,
    PuppetPartRecord,
    PuppetPresetListResult,
    PuppetPresetParameterRecord,
    PuppetPresetRecord,
    PuppetRigRecord,
    PuppetRigResult,
    PuppetSceneArtifactRecord,
)
from .security.paths import PathPolicy
from .tool_metadata import (
    DIAGNOSTIC,
    LIVE_READ,
    LIVE_WRITE,
    OFFLINE_READ,
    OFFLINE_WRITE,
    STATEFUL_WRITE,
    SafetyHints,
)
from .utils.atomic_write import AtomicWriteReceipt, atomic_replace_bytes
from .workflow.surface import register_workflow_surface

logger = logging.getLogger(__name__)

CONFIG = RuntimeConfig.from_env()
PATHS = PathPolicy(CONFIG)
TOOLS = ToolRegistry()
PROMPTS = PromptRegistry()
RESOURCES = ResourceRegistry()

_parser = FCPXMLParser()
_validator = FCPXMLValidator()


class _TextToolOutcome(str, ToolOutcome):
    """A typed outcome that remains accepted by legacy string consumers."""

    def __new__(
        cls,
        text: str,
        structured: object,
    ) -> Self:
        return str.__new__(cls, text)


def catalog_expectations(
    profile: Profile,
) -> tuple[frozenset[str], frozenset[str]]:
    visible_tools = TOOLS.for_profile(profile)
    visible_tool_names = frozenset(
        definition.name for definition in visible_tools
    )
    visible_prompt_names = frozenset(
        definition.name
        for definition in PROMPTS.for_tools(visible_tool_names)
    )
    return visible_tool_names, visible_prompt_names


def _resolve_input(
    path: str,
    *,
    suffixes: Collection[str] = (),
    kind: str = "file",
) -> Path:
    return PATHS.resolve_input(path, suffixes=suffixes, kind=kind)


def _resolve_output(
    output_path: str,
    *,
    input_path: Path | None = None,
    default_name: str | None = None,
    suffixes: Collection[str] = (),
) -> Path:
    return PATHS.resolve_output(
        output_path or None,
        input_path=input_path,
        default_name=default_name,
        suffixes=suffixes,
    )


def _save_modifier(modifier: FCPXMLModifier, output_path: str = "") -> Path:
    destination = _resolve_output(
        output_path,
        input_path=modifier.path,
        suffixes={".fcpxml"},
    )
    return modifier.save(destination, event_format=CONFIG.log_format)


def _save_modifier_receipt(
    modifier: FCPXMLModifier,
    output_path: str = "",
    *,
    validate_candidate: Callable[[Path], None] | None = None,
) -> FCPXMLTransactionReceipt:
    destination = _resolve_output(
        output_path,
        input_path=modifier.path,
        suffixes={".fcpxml"},
    )
    if validate_candidate is None:
        return modifier.save_with_receipt(
            destination,
            event_format=CONFIG.log_format,
        )
    xml_text = modifier.serialize().decode("utf-8")
    return commit_fcpxml(
        source=modifier.path,
        destination=destination,
        xml_text=xml_text,
        validate_candidate=validate_candidate,
        event_format=CONFIG.log_format,
        operation="modifier_save",
    )


def _receipt_result(
    receipt: FCPXMLTransactionReceipt,
) -> TransactionReceiptResult:
    return TransactionReceiptResult(
        transaction_id=receipt.transaction_id,
        source=str(receipt.source) if receipt.source is not None else None,
        destination=str(receipt.destination),
        backup_path=(
            str(receipt.backup_path)
            if receipt.backup_path is not None
            else None
        ),
        input_sha256=receipt.input_sha256,
        prior_sha256=receipt.prior_sha256,
        output_sha256=receipt.output_sha256,
        validation_warnings=list(receipt.validation_warnings),
        elapsed_ms=receipt.elapsed_ms,
        disposition=receipt.disposition,
    )


def _atomic_receipt_result(
    receipt: AtomicWriteReceipt,
    *,
    source: ArtifactReference,
) -> TransactionReceiptResult:
    return TransactionReceiptResult(
        transaction_id=receipt.transaction_id,
        source=source.path,
        destination=str(receipt.destination),
        backup_path=(
            str(receipt.backup_path)
            if receipt.backup_path is not None
            else None
        ),
        input_sha256=source.sha256,
        prior_sha256=receipt.prior_sha256,
        output_sha256=receipt.output_sha256,
        validation_warnings=[],
        elapsed_ms=receipt.elapsed_ms,
        disposition="committed",
    )


def _raise_validation_failure(message: str) -> None:
    raise FCPMCPError(ErrorCode.VALIDATION_FAILED, message)


def _validate_resolve_export(path: Path) -> None:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise FCPMCPError(
            ErrorCode.VALIDATION_FAILED,
            "Resolve export is not valid XML",
        ) from error
    if root.tag != "fcpxml" or root.get("version") != "1.9":
        _raise_validation_failure(
            "Resolve export must be FCPXML version 1.9"
        )


def _validate_fcp7_export(path: Path) -> None:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise FCPMCPError(
            ErrorCode.VALIDATION_FAILED,
            "FCP7 export is not valid XML",
        ) from error
    if root.tag != "xmeml" or root.get("version") != "5":
        _raise_validation_failure(
            "FCP7 export must be XMEML version 5"
        )


def _validate_edl_export(
    path: Path,
    *,
    expected_edit_count: int,
) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise FCPMCPError(
            ErrorCode.VALIDATION_FAILED,
            "EDL export is not valid UTF-8",
        ) from error
    if (
        len(lines) < 2
        or not lines[0].startswith("TITLE: ")
        or not lines[1].startswith("FCM: ")
    ):
        _raise_validation_failure(
            "EDL export is missing its required header"
        )
    edit_count = sum(
        len(line) >= 3 and line[:3].isdigit()
        for line in lines
    )
    if edit_count != expected_edit_count:
        _raise_validation_failure(
            "EDL export edit count is inconsistent"
        )


def _artifact_reference(
    receipt: FCPXMLTransactionReceipt,
) -> ArtifactReference:
    return ArtifactReference(
        path=str(receipt.destination),
        media_type="application/vnd.apple.fcpxml+xml",
        sha256=receipt.output_sha256,
        size_bytes=receipt.destination.stat().st_size,
    )


def _artifact_reference_for_path(
    path: Path,
    *,
    media_type: str = "application/vnd.apple.fcpxml+xml",
) -> ArtifactReference:
    resolved = path.resolve()
    digest = hashlib.sha256()
    with resolved.open("rb") as artifact:
        for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
            digest.update(chunk)
    return ArtifactReference(
        path=str(resolved),
        media_type=media_type,
        sha256=digest.hexdigest(),
        size_bytes=resolved.stat().st_size,
    )


_MEDIA_TYPES_BY_SUFFIX = {
    ".avi": "video/x-msvideo",
    ".flac": "audio/flac",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".mid": "audio/midi",
    ".midi": "audio/midi",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".wav": "audio/wav",
    ".webm": "video/webm",
}


def _detected_media_type(path: Path) -> str | None:
    with path.open("rb") as media_file:
        header = media_file.read(64)
        if header.startswith(b"\xff\xd8\xff"):
            media_file.seek(-2, 2)
            return (
                "image/jpeg"
                if media_file.read(2) == b"\xff\xd9"
                else None
            )
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header[:4] in {b"II*\x00", b"MM\x00*"}:
        return "image/tiff"
    if header.startswith(b"fLaC"):
        return "audio/flac"
    if header.startswith(b"RIFF") and header[8:12] == b"WAVE":
        return "audio/wav"
    if header.startswith(b"RIFF") and header[8:12] == b"AVI ":
        return "video/x-msvideo"
    if header.startswith(b"MThd") and header[4:8] == b"\x00\x00\x00\x06":
        return "audio/midi"
    if header.startswith(b"ID3") or (
        len(header) >= 2
        and header[0] == 0xFF
        and header[1] & 0xE0 == 0xE0
    ):
        return "audio/mpeg"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in {b"qt  ", b"moov"}:
            return "video/quicktime"
        return "video/mp4"
    if header.startswith(b"\x1aE\xdf\xa3"):
        return (
            "video/webm"
            if b"webm" in header.lower()
            else "video/x-matroska"
        )
    return None


def _media_source_artifact_reference(path: Path) -> ArtifactReference:
    resolved = path.resolve()
    return _artifact_reference_for_path(
        resolved,
        media_type=(
            _detected_media_type(resolved)
            if resolved.stat().st_size
            else None
        )
        or "application/octet-stream",
    )


def _read_midi_vlq(
    data: bytes,
    cursor: int,
    end: int,
) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if cursor >= end:
            _raise_validation_failure(
                "MIDI artifact contains a truncated variable-length value"
            )
        byte = data[cursor]
        cursor += 1
        value = (value << 7) | (byte & 0x7F)
        if byte < 0x80:
            return value, cursor
    _raise_validation_failure(
        "MIDI artifact contains an oversized variable-length value"
    )


def _validate_midi_track(track: bytes) -> None:
    cursor = 0
    running_status: int | None = None
    while cursor < len(track):
        _, cursor = _read_midi_vlq(track, cursor, len(track))
        if cursor >= len(track):
            _raise_validation_failure(
                "MIDI artifact contains a truncated event"
            )

        status_byte = track[cursor]
        if status_byte < 0x80:
            if running_status is None:
                _raise_validation_failure(
                    "MIDI artifact uses running status without a prior event"
                )
            status = running_status
        else:
            status = status_byte
            cursor += 1

        if 0x80 <= status <= 0xEF:
            running_status = status
            data_length = 1 if status >> 4 in {0xC, 0xD} else 2
            if cursor + data_length > len(track):
                _raise_validation_failure(
                    "MIDI artifact contains truncated channel data"
                )
            if any(
                byte >= 0x80
                for byte in track[cursor : cursor + data_length]
            ):
                _raise_validation_failure(
                    "MIDI artifact channel data is out of range"
                )
            cursor += data_length
            continue

        running_status = None
        if status == 0xFF:
            if cursor >= len(track):
                _raise_validation_failure(
                    "MIDI artifact contains a truncated meta event"
                )
            meta_type = track[cursor]
            cursor += 1
            length, cursor = _read_midi_vlq(
                track,
                cursor,
                len(track),
            )
            if cursor + length > len(track):
                _raise_validation_failure(
                    "MIDI artifact contains truncated meta-event data"
                )
            cursor += length
            if meta_type == 0x2F:
                if length != 0 or cursor != len(track):
                    _raise_validation_failure(
                        "MIDI end-of-track evidence is malformed"
                    )
                return
            continue

        if status in {0xF0, 0xF7}:
            length, cursor = _read_midi_vlq(
                track,
                cursor,
                len(track),
            )
            if cursor + length > len(track):
                _raise_validation_failure(
                    "MIDI artifact contains truncated system-exclusive data"
                )
            cursor += length
            continue

        _raise_validation_failure(
            "MIDI artifact contains an unsupported system event"
        )

    _raise_validation_failure(
        "MIDI track is missing required end-of-track evidence"
    )


def _validate_midi_artifact(path: Path) -> None:
    data = path.read_bytes()
    if len(data) < 14 or data[:4] != b"MThd":
        _raise_validation_failure(
            "MIDI artifact is missing its complete SMF header"
        )
    header_length = int.from_bytes(data[4:8], "big")
    header_end = 8 + header_length
    if header_length < 6 or header_end > len(data):
        _raise_validation_failure(
            "MIDI artifact has a truncated SMF header"
        )
    format_number = int.from_bytes(data[8:10], "big")
    track_count = int.from_bytes(data[10:12], "big")
    division = int.from_bytes(data[12:14], "big")
    if (
        format_number not in {0, 1, 2}
        or track_count == 0
        or (format_number == 0 and track_count != 1)
        or division == 0
    ):
        _raise_validation_failure(
            "MIDI artifact has invalid SMF header fields"
        )
    if division & 0x8000:
        smpte_format = ((division >> 8) & 0xFF) - 256
        ticks_per_frame = division & 0xFF
        if (
            smpte_format not in {-24, -25, -29, -30}
            or ticks_per_frame == 0
        ):
            _raise_validation_failure(
                "MIDI artifact has an invalid SMPTE division"
            )

    cursor = header_end
    for _ in range(track_count):
        if cursor + 8 > len(data) or data[cursor : cursor + 4] != b"MTrk":
            _raise_validation_failure(
                "MIDI artifact is missing a declared track chunk"
            )
        track_length = int.from_bytes(
            data[cursor + 4 : cursor + 8],
            "big",
        )
        track_start = cursor + 8
        track_end = track_start + track_length
        if track_end > len(data):
            _raise_validation_failure(
                "MIDI artifact contains a truncated track chunk"
            )
        _validate_midi_track(data[track_start:track_end])
        cursor = track_end
    if cursor != len(data):
        _raise_validation_failure(
            "MIDI artifact contains undeclared trailing bytes"
        )


def _validate_decodable_media(path: Path, media_type: str) -> None:
    from .media.ffprobe import _find_ffmpeg, _run_checked

    stream_map = (
        "0:v:0"
        if media_type in {"image/jpeg", "image/png"}
        else "0:a:0"
    )
    try:
        _run_checked(
            [
                _find_ffmpeg(),
                "-v",
                "error",
                "-xerror",
                "-err_detect",
                "explode",
                "-i",
                str(path),
                "-map",
                stream_map,
                "-abort_on",
                "empty_output",
                "-f",
                "null",
                "-",
            ],
            timeout=300,
        )
    except FCPMCPError as error:
        if error.code not in {
            ErrorCode.COMMAND_FAILED,
            ErrorCode.OUTPUT_MISSING,
        }:
            raise
        raise FCPMCPError(
            ErrorCode.VALIDATION_FAILED,
            f"Media artifact failed strict decode validation: {path}",
        ) from error


def _media_artifact_reference(path: Path) -> ArtifactReference:
    resolved = path.resolve()
    if not resolved.is_file() or resolved.stat().st_size == 0:
        raise FCPMCPError(
            ErrorCode.OUTPUT_MISSING,
            f"Media artifact is missing or empty: {resolved}",
        )
    expected_type = _MEDIA_TYPES_BY_SUFFIX.get(resolved.suffix.lower())
    detected_type = _detected_media_type(resolved)
    if expected_type is None or detected_type != expected_type:
        raise FCPMCPError(
            ErrorCode.VALIDATION_FAILED,
            (
                "Media artifact content does not match its destination "
                f"format: {resolved}"
            ),
        )
    if detected_type == "audio/midi":
        _validate_midi_artifact(resolved)
    elif detected_type in {
        "image/jpeg",
        "image/png",
        "audio/wav",
        "audio/mpeg",
        "audio/flac",
    }:
        _validate_decodable_media(resolved, detected_type)
    return _artifact_reference_for_path(
        resolved,
        media_type=detected_type,
    )


def _committed_root(
    receipt: FCPXMLTransactionReceipt,
) -> ET.Element:
    return ET.parse(receipt.destination).getroot()


def _committed_named_element(
    root: ET.Element,
    *,
    name: str,
    tags: Collection[str],
) -> ET.Element:
    element = next(
        (
            candidate
            for candidate in root.iter()
            if candidate.tag in tags and candidate.get("name") == name
        ),
        None,
    )
    if element is None:
        raise RuntimeError(
            f"Committed FCPXML is missing expected entity '{name}'"
        )
    return element


def _clip_mutation_record(element: ET.Element) -> ClipMutationRecord:
    return ClipMutationRecord(
        name=element.get("name", ""),
        element_type=element.tag,
        offset=element.get("offset", ""),
        start=element.get("start", ""),
        duration=element.get("duration", ""),
        role=assigned_role(element) or "",
        ref=element.get("ref", ""),
    )


def _spine_clip_names(root: ET.Element) -> list[str]:
    spine = root.find(".//spine")
    if spine is None:
        raise RuntimeError("Committed FCPXML is missing its timeline spine")
    return [
        child.get("name", "")
        for child in spine
        if child.tag != "transition"
    ]


def _save_generator(
    generator: FCPXMLGenerator,
    output_path: str,
    *,
    default_name: str,
) -> Path:
    destination = _resolve_output(
        output_path,
        default_name=default_name,
        suffixes={".fcpxml"},
    )
    return generator.save(destination, event_format=CONFIG.log_format)


def _save_generator_receipt(
    generator: FCPXMLGenerator,
    output_path: str,
    *,
    default_name: str,
    validate_candidate: Callable[[Path], None] | None = None,
) -> FCPXMLTransactionReceipt:
    destination = _resolve_output(
        output_path,
        default_name=default_name,
        suffixes={".fcpxml"},
    )
    return commit_fcpxml(
        source=None,
        destination=destination,
        xml_text=f"{generator.to_string()}\n",
        validate_candidate=validate_candidate,
        event_format=CONFIG.log_format,
        operation="generator_save",
    )


def _generation_evidence(path: Path) -> tuple[str, int, float]:
    root = ET.parse(path).getroot()
    project = next(root.iter("project"), None)
    spine = root.find(".//spine")
    if project is None or spine is None:
        _raise_validation_failure(
            "Generated FCPXML is missing project or timeline evidence"
        )
    selected = [child for child in spine if child.tag != "transition"]
    duration_seconds = sum(
        RationalTime.from_fcpxml(
            child.get("duration", "0s")
        ).to_seconds()
        for child in selected
    )
    return project.get("name", ""), len(selected), duration_seconds


def _save_generation_result(
    generator: FCPXMLGenerator,
    output_path: str,
    *,
    default_name: str,
) -> tuple[FCPXMLTransactionReceipt, FCPXMLGenerationResult]:
    evidence = ("", 0, 0.0)

    def validate_generation(candidate: Path) -> None:
        nonlocal evidence
        evidence = _generation_evidence(candidate)

    receipt = _save_generator_receipt(
        generator,
        output_path,
        default_name=default_name,
        validate_candidate=validate_generation,
    )
    project, selected_clip_count, target_duration_seconds = evidence
    return receipt, FCPXMLGenerationResult(
        project=project,
        selected_clip_count=selected_clip_count,
        target_duration_seconds=target_duration_seconds,
        destination=_artifact_reference(receipt),
        receipt=_receipt_result(receipt),
    )


def _save_puppet_generation(
    generator: FCPXMLGenerator,
    output_path: str,
    *,
    default_name: str,
    expected_project: str,
    rigs: list[PuppetRig],
    animations: list[PartAnimation],
) -> tuple[
    FCPXMLTransactionReceipt,
    str,
    list[PuppetAnimationRecord],
]:
    prepared = _prepare_puppet_generation(
        generator,
        output_path,
        default_name=default_name,
        expected_project=expected_project,
        rigs=rigs,
        animations=animations,
    )
    return _commit_puppet_generation(prepared)


@dataclass(frozen=True)
class _PreparedPuppetGeneration:
    destination: Path
    xml_bytes: bytes
    expected_project: str
    rigs: list[PuppetRig]
    animations: list[PartAnimation]


def _expected_puppet_value(
    keyframe: Keyframe,
    *,
    property_name: str,
    rig: PuppetRig,
) -> str:
    value = keyframe.value
    if property_name == "position" and isinstance(value, tuple):
        value = (
            value[0] + rig.position[0],
            value[1] + rig.position[1],
        )
    if isinstance(value, tuple):
        return f"{value[0]:.1f} {value[1]:.1f}"
    return f"{value:.1f}"


def _puppet_candidate_evidence(
    candidate: Path,
    *,
    expected_project: str,
    rigs: list[PuppetRig],
    animations: list[PartAnimation],
) -> tuple[str, list[PuppetAnimationRecord]]:
    try:
        root = ET.parse(candidate).getroot()
    except (ET.ParseError, OSError) as error:
        raise FCPMCPError(
            ErrorCode.VALIDATION_FAILED,
            "Puppet candidate is not valid XML",
        ) from error

    project = next(root.iter("project"), None)
    if project is None:
        _raise_validation_failure("Puppet candidate is missing its project")
    committed_project = project.get("name", "")
    if committed_project != expected_project:
        _raise_validation_failure(
            "Puppet candidate project does not match the request"
        )

    expected_part_count = sum(len(rig.parts) for rig in rigs)
    clips = root.findall(".//gap/asset-clip")
    if len(clips) != expected_part_count:
        _raise_validation_failure(
            "Puppet candidate part count does not match its rigs"
        )
    clips_by_name: dict[str, ET.Element] = {}
    for clip in clips:
        name = clip.get("name", "")
        if not name or name in clips_by_name:
            _raise_validation_failure(
                "Puppet candidate part identity is ambiguous"
            )
        clips_by_name[name] = clip

    evidence: list[PuppetAnimationRecord] = []
    expected_clip_names: set[str] = set()
    for rig in rigs:
        for part in sorted(rig.parts, key=lambda item: item.z_order):
            clip_name = f"{rig.name}_{part.name}"
            expected_clip_names.add(clip_name)
            clip = clips_by_name.get(clip_name)
            if clip is None:
                _raise_validation_failure(
                    "Puppet candidate is missing a requested rig part"
                )
            expected_animations = [
                animation
                for animation in animations
                if animation.part_name == part.name
            ]
            parameters = clip.findall("./adjust-transform/param")
            if len(parameters) != len(expected_animations):
                _raise_validation_failure(
                    "Puppet candidate animation count does not match "
                    "the requested part"
                )
            for parameter, animation in zip(
                parameters,
                expected_animations,
                strict=True,
            ):
                if parameter.get("name") != animation.property_name:
                    _raise_validation_failure(
                        "Puppet candidate animation property does not "
                        "match the request"
                    )
                actual_keyframes = parameter.findall("keyframe")
                if len(actual_keyframes) != len(animation.keyframes):
                    _raise_validation_failure(
                        "Puppet candidate keyframe count does not match "
                        "the request"
                    )
                keyframe_records: list[PuppetKeyframeRecord] = []
                for actual, expected in zip(
                    actual_keyframes,
                    animation.keyframes,
                    strict=True,
                ):
                    expected_value = _expected_puppet_value(
                        expected,
                        property_name=animation.property_name,
                        rig=rig,
                    )
                    actual_value = actual.get("value", "")
                    if (
                        actual.get("time") != expected.time
                        or actual_value != expected_value
                        or actual.get("interp") != expected.interp
                    ):
                        _raise_validation_failure(
                            "Puppet candidate keyframe does not match "
                            "the request"
                        )
                    values = [
                        float(item)
                        for item in actual_value.split()
                    ]
                    keyframe_records.append(
                        PuppetKeyframeRecord(
                            time=actual.get("time", ""),
                            value=(
                                values
                                if len(values) == 2
                                else values[0]
                            ),
                            interp=actual.get("interp", ""),
                        )
                    )
                evidence.append(
                    PuppetAnimationRecord(
                        rig_name=rig.name,
                        part_name=part.name,
                        property_name=animation.property_name,
                        keyframes=keyframe_records,
                    )
                )
    if set(clips_by_name) != expected_clip_names:
        _raise_validation_failure(
            "Puppet candidate contains unexpected rig parts"
        )
    return committed_project, evidence


def _validate_prepared_puppet_generation(
    candidate: Path,
    prepared: _PreparedPuppetGeneration,
) -> tuple[str, list[PuppetAnimationRecord]]:
    validation = _validator.validate_file(candidate)
    if not validation.valid:
        _raise_validation_failure(
            "Puppet candidate failed FCPXML validation"
        )
    return _puppet_candidate_evidence(
        candidate,
        expected_project=prepared.expected_project,
        rigs=prepared.rigs,
        animations=prepared.animations,
    )


def _prepare_puppet_generation(
    generator: FCPXMLGenerator,
    output_path: str,
    *,
    default_name: str,
    expected_project: str,
    rigs: list[PuppetRig],
    animations: list[PartAnimation],
) -> _PreparedPuppetGeneration:
    prepared = _PreparedPuppetGeneration(
        destination=_resolve_output(
            output_path,
            default_name=default_name,
            suffixes={".fcpxml"},
        ),
        xml_bytes=f"{generator.to_string()}\n".encode(),
        expected_project=expected_project,
        rigs=rigs,
        animations=animations,
    )
    with tempfile.TemporaryDirectory() as temporary_directory:
        candidate = Path(temporary_directory) / "candidate.fcpxml"
        candidate.write_bytes(prepared.xml_bytes)
        _validate_prepared_puppet_generation(candidate, prepared)
    return prepared


def _commit_puppet_generation(
    prepared: _PreparedPuppetGeneration,
) -> tuple[
    FCPXMLTransactionReceipt,
    str,
    list[PuppetAnimationRecord],
]:
    evidence: tuple[str, list[PuppetAnimationRecord]] = ("", [])

    def validate_puppet_generation(candidate: Path) -> None:
        nonlocal evidence
        evidence = _puppet_candidate_evidence(
            candidate,
            expected_project=prepared.expected_project,
            rigs=prepared.rigs,
            animations=prepared.animations,
        )

    receipt = commit_fcpxml_bytes(
        source=None,
        destination=prepared.destination,
        xml_bytes=prepared.xml_bytes,
        validate_candidate=validate_puppet_generation,
        event_format=CONFIG.log_format,
        operation="puppet_generator_save",
    )
    committed_project, animations = evidence
    return receipt, committed_project, animations


def _load_json(raw: str, label: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be valid JSON: {error.msg}",
        ) from error


def _load_json_list(raw: str, label: str) -> list[Any]:
    value = _load_json(raw, label)
    if not isinstance(value, list):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be a JSON array",
        )
    return value


def _load_json_object(raw: str, label: str) -> dict[str, Any]:
    value = _load_json(raw, label)
    if not isinstance(value, dict):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be a JSON object",
        )
    return value


def _parse_time(raw: str, label: str) -> RationalTime:
    return compose_ops.parse_time(raw, label)


def _parse_positive_time(raw: str, label: str) -> RationalTime:
    return compose_ops.parse_positive_time(raw, label)


def _parse_nonnegative_time(raw: str, label: str) -> RationalTime:
    parsed = _parse_time(raw, label)
    if parsed.numerator < 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be nonnegative: {raw}",
        )
    return parsed


def _require_puppet_project_name(project_name: str) -> None:
    if not project_name:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "project_name must not be empty",
        )


def _preflight_scene_destination_aliases(
    out_dir: Path,
    destinations: list[Path],
) -> None:
    with tempfile.TemporaryDirectory(
        prefix=".puppet-scene-probe-",
        dir=out_dir,
    ) as probe_directory:
        probe_root = Path(probe_directory)
        for destination in destinations:
            try:
                with (probe_root / destination.name).open("xb"):
                    pass
            except FileExistsError as error:
                raise FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    (
                        "Scene names resolve to duplicate output "
                        "destinations on this filesystem"
                    ),
                ) from error


def _resolve_clip_sources(
    clips: list[Any],
) -> list[dict[str, Any]]:
    resolved_clips = []
    for index, clip in enumerate(clips):
        if (
            not isinstance(clip, dict)
            or not isinstance(clip.get("src"), str)
            or not isinstance(clip.get("duration"), str)
        ):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                (
                    f"clips_json[{index}] must be an object with string "
                    "src and duration fields"
                ),
            )
        resolved = dict(clip)
        resolved["src"] = str(_resolve_input(str(clip["src"])))
        _parse_time(resolved["duration"], "clip duration")
        if "start" in resolved:
            if not isinstance(resolved["start"], str):
                raise FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    f"clips_json[{index}].start must be a string",
                )
            _parse_time(str(resolved["start"]), "clip start")
        if "asset_duration" in resolved:
            if not isinstance(resolved["asset_duration"], str):
                raise FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    f"clips_json[{index}].asset_duration must be a string",
                )
            _parse_time(
                str(resolved["asset_duration"]),
                "clip asset_duration",
            )
        resolved_clips.append(resolved)
    return resolved_clips


def _resolve_rig_images(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Each rig must be an object with a string name",
        )
    resolved = dict(data)
    resolved_parts = []
    parts = data.get("parts", [])
    if not isinstance(parts, list):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Rig parts must be a JSON array",
        )
    if not parts:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Each rig must contain at least one part",
        )
    for index, part in enumerate(parts):
        if (
            not isinstance(part, dict)
            or not isinstance(part.get("name"), str)
            or not isinstance(part.get("image"), str)
        ):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"parts[{index}] must contain string name and image fields",
            )
        resolved_part = dict(part)
        resolved_part["image"] = str(
            _resolve_input(
                str(part["image"]),
                suffixes={".png", ".jpg", ".jpeg", ".tif", ".tiff"},
            )
        )
        resolved_parts.append(resolved_part)
    resolved["parts"] = resolved_parts
    return resolved


def _load_rigs(raw: str, label: str = "rigs_json") -> list[dict[str, Any]]:
    value = _load_json(raw, label)
    if isinstance(value, dict):
        values = [value]
    elif isinstance(value, list):
        values = value
    else:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must be a JSON object or array",
        )
    if not values:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"{label} must contain at least one rig",
        )
    return [_resolve_rig_images(data) for data in values]


def _puppet_part_record(part: PuppetPart) -> PuppetPartRecord:
    return PuppetPartRecord(
        name=part.name,
        image=part.image_path,
        position=[float(part.position[0]), float(part.position[1])],
        scale=float(part.scale),
        rotation=float(part.rotation),
        anchor=[float(part.anchor[0]), float(part.anchor[1])],
        z_order=part.z_order,
        width=part.width,
        height=part.height,
    )


def _puppet_rig_record(rig: PuppetRig) -> PuppetRigRecord:
    return PuppetRigRecord(
        name=rig.name,
        position=[float(rig.position[0]), float(rig.position[1])],
        parts=[_puppet_part_record(part) for part in rig.parts],
    )


def _persist_puppet_rig(result: PuppetRigResult) -> None:
    rig_directory = CONFIG.state_dir / "puppet_rigs"
    rig_directory.mkdir(parents=True, exist_ok=True)
    rig_name = result.rig.name
    stem = "".join(
        character if character.isalnum() or character in {"-", "_"} else "_"
        for character in rig_name
    )[:48] or "rig"
    digest = hashlib.sha256(rig_name.encode("utf-8")).hexdigest()[:12]
    destination = rig_directory / f"{stem}-{digest}.json"
    payload = f"{result.model_dump_json(indent=2)}\n".encode()

    def validate(candidate: Path) -> None:
        try:
            persisted = PuppetRigResult.model_validate_json(
                candidate.read_bytes()
            )
        except (OSError, ValueError) as error:
            raise FCPMCPError(
                ErrorCode.VALIDATION_FAILED,
                "Persisted puppet rig is not valid structured JSON",
            ) from error
        if persisted != result:
            raise FCPMCPError(
                ErrorCode.VALIDATION_FAILED,
                "Persisted puppet rig does not match the validated rig",
            )

    atomic_replace_bytes(
        destination,
        payload,
        validate=validate,
        event_format=CONFIG.log_format,
    )


def _parse_doc(path: str) -> FCPXMLDocument:
    """Parse an FCPXML file and return the document."""
    return _parser.parse(_resolve_input(path, suffixes={".fcpxml"}))


def _serializable(obj: Any) -> Any:
    """Make dataclass/enum objects JSON-serializable."""
    if hasattr(obj, "__dataclass_fields__"):
        d = {}
        for k, v in asdict(obj).items():
            if k.startswith("_"):
                continue
            d[k] = v
        return d
    return obj


# ============================================================================
# Category 0: Runtime diagnostics (1 tool)
# ============================================================================

@TOOLS.tool(tool_class=ToolClass.INSPECT, safety_hints=DIAGNOSTIC)
async def fcp_doctor() -> DoctorReport:
    """Report structured runtime readiness without prompting or mutating user data."""

    async def catalog() -> tuple[tuple[str, ...], tuple[str, ...]]:
        tools = await mcp.list_tools()
        prompts = await mcp.list_prompts()
        return (
            tuple(tool.name for tool in tools),
            tuple(prompt.name for prompt in prompts),
        )

    visible_tool_names, visible_prompt_names = catalog_expectations(
        CONFIG.profile
    )
    return await collect_doctor(
        CONFIG,
        catalog_provider=catalog,
        expected_tool_names=visible_tool_names,
        expected_prompt_names=visible_prompt_names,
    )


# ============================================================================
# Category 2: FCPXML Analysis (12 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=FCPXMLSummaryResult,
)
def fcpxml_parse(path: str) -> ToolOutcome[FCPXMLSummaryResult]:
    """Parse an FCPXML file and return a structure summary.

    Args:
        path: Path to .fcpxml file (absolute or relative to FCP_PROJECTS_DIR)
    """
    doc = _parse_doc(path)
    projects = doc.all_projects
    summary = {
        "version": doc.version,
        "formats": len(doc.formats),
        "assets": len(doc.assets),
        "effects": len(doc.effects),
        "projects": [
            {
                "name": p.name,
                "has_sequence": p.sequence is not None,
                "clip_count": p.sequence.spine.clip_count if p.sequence and p.sequence.spine else 0,
                "duration": p.sequence.duration.to_fcpxml() if p.sequence else "0s",
            }
            for p in projects
        ],
    }
    return ToolOutcome(
        text=json.dumps(summary, indent=2),
        structured=FCPXMLSummaryResult.model_validate(summary),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=ClipListResult,
)
def fcpxml_list_clips(
    path: str,
    project_name: str = "",
) -> ToolOutcome[ClipListResult]:
    """List all clips in the timeline with timecodes, durations, and roles.

    Args:
        path: Path to .fcpxml file
        project_name: Optional project name filter (uses first project if empty)
    """
    doc = _parse_doc(path)
    fmt = next(iter(doc.formats.values())) if doc.formats else None
    fps = fmt.fps if fmt else 29.97

    clips_data = []
    clip_records = []
    for project in doc.all_projects:
        if project_name and project.name != project_name:
            continue
        if not project.sequence or not project.sequence.spine:
            continue
        for i, clip in enumerate(project.sequence.spine.clips):
            clips_data.append(
                {
                    "index": i,
                    "name": clip.name,
                    "type": clip.clip_type.value,
                    "offset": clip.offset.to_timecode(fps),
                    "offset_raw": clip.offset.to_fcpxml(),
                    "start": clip.start.to_fcpxml(),
                    "duration": f"{clip.duration.to_seconds():.3f}s",
                    "duration_raw": clip.duration.to_fcpxml(),
                    "role": clip.role,
                    "ref": clip.ref,
                    "connected_clips": len(clip.connected_clips),
                    "markers": len(clip.markers),
                }
            )
            clip_records.append(
                ClipRecord(
                    index=i,
                    name=clip.name,
                    clip_type=clip.clip_type.value,
                    offset=clip.offset.to_timecode(fps),
                    offset_raw=clip.offset.to_fcpxml(),
                    start=clip.start.to_fcpxml(),
                    duration_seconds=clip.duration.to_seconds(),
                    duration_raw=clip.duration.to_fcpxml(),
                    role=clip.role,
                    ref=clip.ref,
                    connected_clip_count=len(clip.connected_clips),
                    marker_count=len(clip.markers),
                )
            )
    return ToolOutcome(
        text=json.dumps(clips_data, indent=2),
        structured=ClipListResult(clips=clip_records),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=MarkerListResult,
)
def fcpxml_list_markers(path: str) -> ToolOutcome[MarkerListResult]:
    """List all markers, chapter markers, and keywords across all clips.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    fmt = next(iter(doc.formats.values())) if doc.formats else None
    fps = fmt.fps if fmt else 29.97

    markers = []
    marker_records = []
    keyword_records = []
    for project in doc.all_projects:
        if not project.sequence or not project.sequence.spine:
            continue
        for clip in project.sequence.spine.clips:
            for m in clip.markers:
                markers.append(
                    {
                        "clip": clip.name,
                        "type": m.marker_type.value,
                        "value": m.value,
                        "note": m.note,
                        "start": m.start.to_timecode(fps),
                        "start_raw": m.start.to_fcpxml(),
                    }
                )
                marker_records.append(
                    MarkerRecord(
                        clip=clip.name,
                        marker_type=m.marker_type.value,
                        value=m.value,
                        note=m.note,
                        start_timecode=m.start.to_timecode(fps),
                        start_raw=m.start.to_fcpxml(),
                    )
                )
            for kw in clip.keywords:
                markers.append(
                    {
                        "clip": clip.name,
                        "type": "keyword",
                        "value": kw.value,
                        "start": kw.start.to_fcpxml(),
                        "duration": kw.duration.to_fcpxml(),
                    }
                )
                keyword_records.append(
                    KeywordRecord(
                        clip=clip.name,
                        value=kw.value,
                        start_raw=kw.start.to_fcpxml(),
                        duration_raw=kw.duration.to_fcpxml(),
                    )
                )
    return ToolOutcome(
        text=json.dumps(markers, indent=2),
        structured=MarkerListResult(
            markers=marker_records,
            keywords=keyword_records,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=PacingAnalysisResult,
)
def fcpxml_analyze_pacing(path: str) -> ToolOutcome[PacingAnalysisResult]:
    """Analyze shot pacing — average/median shot length, distribution histogram.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    results = analyze_pacing(doc)
    legacy_payload = [_serializable(result) for result in results]
    analyses = [
        PacingRecord(
            average_shot_length=result.average_shot_length,
            median_shot_length=result.median_shot_length,
            std_deviation=result.std_deviation,
            shortest_shot=result.shortest_shot,
            longest_shot=result.longest_shot,
            pacing_curve=result.pacing_curve,
            histogram=PacingHistogram(
                under_one_second=result.histogram.get("< 1s", 0),
                one_to_three_seconds=result.histogram.get("1-3s", 0),
                three_to_five_seconds=result.histogram.get("3-5s", 0),
                five_to_ten_seconds=result.histogram.get("5-10s", 0),
                ten_to_thirty_seconds=result.histogram.get("10-30s", 0),
                thirty_seconds_or_more=result.histogram.get("30s+", 0),
            ),
        )
        for result in results
    ]
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=PacingAnalysisResult(analyses=analyses),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=GapDetectionResult,
)
def fcpxml_detect_gaps(path: str) -> ToolOutcome[GapDetectionResult]:
    """Find all gaps in the timeline.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    gaps = detect_gaps(doc)
    legacy_payload = [_serializable(gap) for gap in gaps]
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=GapDetectionResult(
            count=len(legacy_payload),
            gaps=legacy_payload,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=FlashFrameDetectionResult,
)
def fcpxml_detect_flash_frames(
    path: str,
    max_frames: int = 2,
) -> ToolOutcome[FlashFrameDetectionResult]:
    """Find clips shorter than max_frames (potential flash frames / accidental edits).

    Args:
        path: Path to .fcpxml file
        max_frames: Maximum frame count to flag (default 2)
    """
    doc = _parse_doc(path)
    flashes = detect_flash_frames(doc, max_frames=max_frames)
    legacy_payload = [_serializable(flash) for flash in flashes]
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=FlashFrameDetectionResult(
            max_frames=max_frames,
            count=len(legacy_payload),
            items=legacy_payload,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=DuplicateDetectionResult,
)
def fcpxml_detect_duplicates(
    path: str,
) -> ToolOutcome[DuplicateDetectionResult]:
    """Find clips that use the same source media.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    dupes = detect_duplicates(doc)
    legacy_payload = [_serializable(dupe) for dupe in dupes]
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=DuplicateDetectionResult(groups=legacy_payload),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=FCPXMLValidationResult,
)
def fcpxml_validate(path: str) -> ToolOutcome[FCPXMLValidationResult]:
    """Validate FCPXML structure and report errors/warnings.

    Args:
        path: Path to .fcpxml file
    """
    result = _validator.validate_file(
        _resolve_input(path, suffixes={".fcpxml"})
    )
    summary = result.summary()
    return ToolOutcome(
        text=summary,
        structured=FCPXMLValidationResult(
            valid=result.valid,
            issues=[_serializable(issue) for issue in result.issues],
            error_count=len(result.errors),
            warning_count=len(result.warnings),
            info_count=(
                len(result.issues) - len(result.errors) - len(result.warnings)
            ),
            summary=summary,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=EffectInventoryResult,
)
def fcpxml_list_effects(path: str) -> ToolOutcome[EffectInventoryResult]:
    """List all effects and transitions applied to clips.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    effects = []
    applied_records = []
    for project in doc.all_projects:
        if not project.sequence or not project.sequence.spine:
            continue
        for clip in project.sequence.spine.clips:
            for effect in clip.effects:
                effects.append(
                    {
                        "clip": clip.name,
                        "effect_name": effect.name,
                        "effect_ref": effect.ref,
                        "enabled": effect.enabled,
                        "parameters": effect.parameters,
                    }
                )
                applied_records.append(
                    AppliedEffectRecord(
                        clip=clip.name,
                        effect_name=effect.name,
                        effect_ref=effect.ref,
                        enabled=effect.enabled,
                        parameters=[
                            EffectParameterRecord(name=name, value=value)
                            for name, value in effect.parameters.items()
                        ],
                    )
                )
    # Also list effect resources
    resources = [{"id": k, "name": v.name, "uid": v.uid} for k, v in doc.effects.items()]
    legacy_payload = {"applied": effects, "available": resources}
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=EffectInventoryResult(
            applied=applied_records,
            available=resources,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=RoleListResult,
)
def fcpxml_list_roles(path: str) -> ToolOutcome[RoleListResult]:
    """List all roles and subroles used in the timeline.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    roles = set()
    for clip in doc.all_clips:
        if clip.role:
            roles.add(clip.role)
        for cc in clip.connected_clips:
            if cc.role:
                roles.add(cc.role)
    legacy_payload = {"roles": sorted(roles)}
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=RoleListResult.model_validate(legacy_payload),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=TimelineStatsResult,
)
def fcpxml_timeline_stats(path: str) -> ToolOutcome[TimelineStatsResult]:
    """Get comprehensive timeline statistics — duration, clip count, resolution, pacing, etc.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    stats = analyze_timeline_stats(doc)
    legacy_payload = [_serializable(project_stats) for project_stats in stats]
    return ToolOutcome(
        text=json.dumps(legacy_payload, indent=2),
        structured=TimelineStatsResult(projects=legacy_payload),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=FCPXMLDiffResult,
)
def fcpxml_diff(
    path_a: str,
    path_b: str,
) -> ToolOutcome[FCPXMLDiffResult]:
    """Compare two FCPXML files and show differences.

    Args:
        path_a: Path to first .fcpxml file
        path_b: Path to second .fcpxml file
    """
    results = diff_files(
        _resolve_input(path_a, suffixes={".fcpxml"}),
        _resolve_input(path_b, suffixes={".fcpxml"}),
    )
    summary = "\n\n".join(result.summary() for result in results)
    project_records = []
    all_changes = []
    for result in results:
        changes = [
            DiffChangeRecord(
                project_a=result.project_a,
                project_b=result.project_b,
                change_type=change.change_type,
                clip_name=change.clip_name,
                details=change.details,
            )
            for change in result.changes
        ]
        counts = DiffCountsRecord(
            added=result.clips_added,
            removed=result.clips_removed,
            moved=result.clips_moved,
            trimmed=result.clips_trimmed,
            unchanged=result.clips_unchanged,
        )
        project_records.append(
            ProjectDiffRecord(
                project_a=result.project_a,
                project_b=result.project_b,
                changes=changes,
                counts=counts,
            )
        )
        all_changes.extend(changes)
    aggregate_counts = DiffCountsRecord(
        added=sum(result.clips_added for result in results),
        removed=sum(result.clips_removed for result in results),
        moved=sum(result.clips_moved for result in results),
        trimmed=sum(result.clips_trimmed for result in results),
        unchanged=sum(result.clips_unchanged for result in results),
    )
    return ToolOutcome(
        text=summary,
        structured=FCPXMLDiffResult(
            projects=project_records,
            changes=all_changes,
            counts=aggregate_counts,
            summary=summary,
        ),
    )


# ============================================================================
# Category 3: FCPXML Editing (25 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=MarkerMutationResult,
)
def fcpxml_add_marker(
    path: str,
    clip_name: str,
    start: str,
    value: str,
    note: str = "",
    marker_type: str = "standard",
    output_path: str = "",
) -> ToolOutcome[MarkerMutationResult]:
    """Add a marker to a clip.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of the clip to add the marker to
        start: Marker position in FCPXML time (e.g., "60060/30000s")
        value: Marker title/value
        note: Optional marker note
        marker_type: "standard" or "chapter"
        output_path: Output file path (default: adds _modified suffix)
    """
    _parse_time(start, "start")
    if marker_type not in {"standard", "chapter"}:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "marker_type must be standard or chapter",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    if not mod.add_marker(clip_name, start, value, note, marker_type):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{clip_name}' not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    clip = _committed_named_element(
        root,
        name=clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    tag = "chapter-marker" if marker_type == "chapter" else "marker"
    marker = next(
        (
            candidate
            for candidate in clip.findall(tag)
            if candidate.get("start") == start
            and candidate.get("value") == value
            and candidate.get("note", "") == note
        ),
        None,
    )
    if marker is None:
        raise RuntimeError("Committed FCPXML is missing the added marker")
    text = f"Marker added. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=MarkerMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            marker=MarkerMutationRecord(
                clip_name=clip_name,
                marker_type=marker_type,
                start=marker.get("start", ""),
                duration=marker.get("duration", ""),
                value=marker.get("value", ""),
                note=marker.get("note", ""),
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=MarkerBatchMutationResult,
)
def fcpxml_batch_add_markers(
    path: str,
    markers_json: str,
    output_path: str = "",
) -> ToolOutcome[MarkerBatchMutationResult]:
    """Add multiple markers at once.

    Args:
        path: Path to .fcpxml file
        markers_json: JSON array of markers, each: {"clip_name": str, "start": str, "value": str, "note"?: str, "type"?: str}
        output_path: Output file path (default: adds _modified suffix)
    """
    markers = _load_json_list(markers_json, "markers_json")
    if not markers:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "markers_json must contain at least one marker",
        )
    for index, marker in enumerate(markers):
        if (
            not isinstance(marker, dict)
            or not isinstance(marker.get("clip_name"), str)
            or not isinstance(marker.get("start"), str)
            or not isinstance(marker.get("value"), str)
        ):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                (
                    f"markers_json[{index}] must contain string clip_name, "
                    "start, and value fields"
                ),
            )
        if marker.get("type", "standard") not in {"standard", "chapter"}:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"markers_json[{index}].type must be standard or chapter",
            )
        _parse_time(marker["start"], f"markers_json[{index}].start")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    count = mod.batch_add_markers(markers)
    if count != len(markers):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"{len(markers) - count} marker target(s) were not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    marker_records = []
    for requested in markers:
        requested_type = requested.get("type", "standard")
        clip = _committed_named_element(
            root,
            name=requested["clip_name"],
            tags={"asset-clip", "clip", "title", "audio", "video"},
        )
        tag = (
            "chapter-marker"
            if requested_type == "chapter"
            else "marker"
        )
        committed = next(
            (
                candidate
                for candidate in clip.findall(tag)
                if candidate.get("start") == requested["start"]
                and candidate.get("value") == requested["value"]
                and candidate.get("note", "") == requested.get("note", "")
            ),
            None,
        )
        if committed is None:
            raise RuntimeError(
                "Committed FCPXML is missing a batch-added marker"
            )
        marker_records.append(
            MarkerMutationRecord(
                clip_name=requested["clip_name"],
                marker_type=requested_type,
                start=committed.get("start", ""),
                duration=committed.get("duration", ""),
                value=committed.get("value", ""),
                note=committed.get("note", ""),
            )
        )
    text = (
        f"{count}/{len(markers)} markers added. "
        f"Saved to: {receipt.destination}"
    )
    return ToolOutcome(
        text=text,
        structured=MarkerBatchMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            requested_count=len(markers),
            changed_count=count,
            markers=marker_records,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=KeywordMutationResult,
)
def fcpxml_add_keyword(
    path: str, clip_name: str, value: str, start: str = "0s",
    duration: str = "", output_path: str = "",
) -> ToolOutcome[KeywordMutationResult]:
    """Add a keyword to a clip.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of the clip
        value: Keyword text
        start: Start time in FCPXML format
        duration: Duration of keyword range (optional)
        output_path: Output file path
    """
    _parse_time(start, "start")
    if duration:
        _parse_time(duration, "duration")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    if not mod.add_keyword(clip_name, value, start, duration or None):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{clip_name}' not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    clip = _committed_named_element(
        root,
        name=clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    keyword = next(
        (
            candidate
            for candidate in clip.findall("keyword")
            if candidate.get("start") == start
            and candidate.get("value") == value
            and candidate.get("duration") == (duration or None)
        ),
        None,
    )
    if keyword is None:
        raise RuntimeError("Committed FCPXML is missing the added keyword")
    text = f"Keyword '{value}' added. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=KeywordMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            keyword=KeywordMutationRecord(
                clip_name=clip_name,
                value=keyword.get("value", ""),
                start=keyword.get("start", ""),
                duration=keyword.get("duration"),
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipMutationResult,
)
def fcpxml_trim_clip(
    path: str, clip_name: str,
    new_start: str = "", new_duration: str = "",
    output_path: str = "",
) -> ToolOutcome[ClipMutationResult]:
    """Trim a clip's source in/out points.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of the clip to trim
        new_start: New source start time (optional)
        new_duration: New duration (optional)
        output_path: Output file path
    """
    if new_start:
        _parse_time(new_start, "new_start")
    if new_duration:
        _parse_time(new_duration, "new_duration")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    original = mod._find_clip_by_name(clip_name)
    before_start = original.get("start", "") if original is not None else ""
    before_duration = (
        original.get("duration", "") if original is not None else ""
    )
    if not mod.trim_clip(clip_name, new_start or None, new_duration or None):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{clip_name}' not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed = _committed_named_element(
        root,
        name=clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    changes = []
    after_start = committed.get("start", "")
    after_duration = committed.get("duration", "")
    if before_start != after_start:
        changes.append(
            ClipFieldMutationRecord(
                field="start",
                before=before_start,
                after=after_start,
            )
        )
    if before_duration != after_duration:
        changes.append(
            ClipFieldMutationRecord(
                field="duration",
                before=before_duration,
                after=after_duration,
            )
        )
    text = f"Clip trimmed. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=ClipMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation="trim",
            clip=_clip_mutation_record(committed),
            created_clip=None,
            changed_fields=changes,
            speed_factor=None,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipMutationResult,
)
def fcpxml_split_clip(
    path: str,
    clip_name: str,
    split_at: str,
    output_path: str = "",
) -> ToolOutcome[ClipMutationResult]:
    """Split a clip at a given offset within the clip.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of the clip to split
        split_at: Offset within the clip to split at (FCPXML time)
        output_path: Output file path
    """
    _parse_time(split_at, "split_at")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    original = mod._find_clip_by_name(clip_name)
    if original is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{clip_name}' not found",
        )
    before_duration = original.get("duration", "")
    if not mod.split_clip(clip_name, split_at):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"split_at must fall strictly inside clip '{clip_name}'",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed_original = _committed_named_element(
        root,
        name=clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    committed_created = _committed_named_element(
        root,
        name=f"{clip_name}_split",
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    after_duration = committed_original.get("duration", "")
    text = f"Clip split. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=ClipMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation="split",
            clip=_clip_mutation_record(committed_original),
            created_clip=_clip_mutation_record(committed_created),
            changed_fields=[
                ClipFieldMutationRecord(
                    field="duration",
                    before=before_duration,
                    after=after_duration,
                )
            ],
            speed_factor=None,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipBatchMutationResult,
)
def fcpxml_delete_clips(
    path: str,
    clip_names_json: str,
    output_path: str = "",
) -> ToolOutcome[ClipBatchMutationResult]:
    """Remove clips from the timeline by name.

    Args:
        path: Path to .fcpxml file
        clip_names_json: JSON array of clip names to delete
        output_path: Output file path
    """
    names = _load_json_list(clip_names_json, "clip_names_json")
    if not names or not all(isinstance(name, str) for name in names):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "clip_names_json must be a nonempty array of strings",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    count = mod.delete_clips(names)
    if count != len(names):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"{len(names) - count} clip target(s) were not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    remaining = _spine_clip_names(root)
    if any(name in remaining for name in names):
        raise RuntimeError(
            "Committed FCPXML still contains a deleted clip target"
        )
    text = (
        f"{count}/{len(names)} clips deleted. "
        f"Saved to: {receipt.destination}"
    )
    return ToolOutcome(
        text=text,
        structured=ClipBatchMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation="delete",
            requested_count=len(names),
            changed_count=count,
            requested_names=names,
            deleted_names=names,
            requested_order=[],
            resulting_order=remaining,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipBatchMutationResult,
)
def fcpxml_reorder_clips(
    path: str,
    clip_names_json: str,
    output_path: str = "",
) -> ToolOutcome[ClipBatchMutationResult]:
    """Reorder clips in the primary spine to match the given name order.

    Args:
        path: Path to .fcpxml file
        clip_names_json: JSON array of clip names in desired order
        output_path: Output file path
    """
    names = _load_json_list(clip_names_json, "clip_names_json")
    if not names or not all(isinstance(name, str) for name in names):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "clip_names_json must be a nonempty array of strings",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    missing = [
        name
        for name in names
        if mod._find_clip_by_name(name) is None
    ]
    if missing:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip target(s) not found: {', '.join(missing)}",
        )
    if not mod.reorder_clips(names):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "Timeline spine not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    resulting_order = _spine_clip_names(root)
    if resulting_order[:len(names)] != names:
        raise RuntimeError(
            "Committed FCPXML does not contain the requested clip order"
        )
    text = f"Clips reordered. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=ClipBatchMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation="reorder",
            requested_count=len(names),
            changed_count=len(names),
            requested_names=names,
            deleted_names=[],
            requested_order=names,
            resulting_order=resulting_order,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TransitionMutationResult,
)
def fcpxml_add_transition(
    path: str, after_clip_name: str,
    duration: str = "30030/30000s", name: str = "Cross Dissolve",
    output_path: str = "",
) -> ToolOutcome[TransitionMutationResult]:
    """Insert a transition after a clip.

    Args:
        path: Path to .fcpxml file
        after_clip_name: Name of the clip to add transition after
        duration: Transition duration (default: 1 second at 29.97)
        name: Transition name
        output_path: Output file path
    """
    _parse_time(duration, "duration")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    if not mod.add_transition(after_clip_name, duration, name):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{after_clip_name}' not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    after_clip = _committed_named_element(
        root,
        name=after_clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    parent = next(
        (
            candidate
            for candidate in root.iter()
            if after_clip in list(candidate)
        ),
        None,
    )
    transition = None
    if parent is not None:
        children = list(parent)
        index = children.index(after_clip)
        if index + 1 < len(children):
            candidate = children[index + 1]
            if (
                candidate.tag == "transition"
                and candidate.get("name") == name
                and candidate.get("duration") == duration
            ):
                transition = candidate
    if transition is None:
        raise RuntimeError(
            "Committed FCPXML is missing the added transition"
        )
    text = f"Transition added. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=TransitionMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            transition=TransitionMutationRecord(
                after_clip_name=after_clip_name,
                name=transition.get("name", ""),
                duration=transition.get("duration", ""),
                offset=transition.get("offset", ""),
                ref=transition.get("ref", ""),
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipMutationResult,
)
def fcpxml_change_speed(
    path: str, clip_name: str, speed_factor: float,
    output_path: str = "",
) -> ToolOutcome[ClipMutationResult]:
    """Change clip playback speed.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of the clip
        speed_factor: Speed multiplier (2.0 = 2x fast, 0.5 = half speed)
        output_path: Output file path
    """
    if speed_factor <= 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "speed_factor must be greater than zero",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    original = mod._find_clip_by_name(clip_name)
    before_duration = (
        original.get("duration", "") if original is not None else ""
    )
    if not mod.change_speed(clip_name, speed_factor):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{clip_name}' not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed = _committed_named_element(
        root,
        name=clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    original_duration = RationalTime.from_fcpxml(
        before_duration or "0s"
    )
    expected_duration = RationalTime(
        round(original_duration.numerator / speed_factor),
        original_duration.denominator,
    ).to_fcpxml()
    expected_time_points = [
        {
            "time": "0s",
            "value": "0s",
            "interp": "smooth2",
        },
        {
            "time": expected_duration,
            "value": original_duration.to_fcpxml(),
            "interp": "smooth2",
        },
    ]
    time_points = committed.findall("./timeMap/timept")
    if (
        committed.get("duration") != expected_duration
        or [point.attrib for point in time_points] != expected_time_points
    ):
        raise RuntimeError(
            "Committed FCPXML speed time map does not encode "
            "the requested factor"
        )
    after_duration = committed.get("duration", "")
    changes = []
    if before_duration != after_duration:
        changes.append(
            ClipFieldMutationRecord(
                field="duration",
                before=before_duration,
                after=after_duration,
            )
        )
    text = (
        f"Speed changed to {speed_factor}x. "
        f"Saved to: {receipt.destination}"
    )
    return ToolOutcome(
        text=text,
        structured=ClipMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation="change_speed",
            clip=_clip_mutation_record(committed),
            created_clip=None,
            changed_fields=changes,
            speed_factor=speed_factor,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=RoleMutationResult,
)
def fcpxml_assign_role(
    path: str, clip_name: str, role: str, output_path: str = "",
) -> ToolOutcome[RoleMutationResult]:
    """Set the audio role on a clip (e.g., "Dialogue", "Music", "Effects").

    Args:
        path: Path to .fcpxml file
        clip_name: Name of the clip
        role: Audio role name
        output_path: Output file path
    """
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    if not mod.assign_role(clip_name, role):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Clip '{clip_name}' not found",
        )
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed = _committed_named_element(
        root,
        name=clip_name,
        tags={"asset-clip", "clip", "title", "audio", "video"},
    )
    if assigned_role(committed) != role:
        raise RuntimeError(
            "Committed FCPXML is missing the assigned role"
        )
    text = f"Role '{role}' assigned. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text,
        structured=RoleMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            assignment=RoleMutationRecord(
                clip_name=clip_name,
                role=assigned_role(committed) or "",
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TimelineElementMutationResult,
)
def fcpxml_add_title(
    path: str,
    text: str,
    duration: str = "150150/30000s",
    position: str = "end",
    output_path: str = "",
) -> ToolOutcome[TimelineElementMutationResult]:
    """Add a title clip to the timeline.

    Args:
        path: Path to .fcpxml file
        text: Title text
        duration: Title duration in FCPXML time
        position: "start", "end", or clip name to insert after
        output_path: Output file path
    """
    _parse_time(duration, "duration")
    # For titles we need to generate a title element referencing Basic Title
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))

    # Find or create a title effect resource
    title_ref = ""
    title_resources = mod.root.find("resources")
    if title_resources is not None:
        for el in title_resources:
            if el.tag == "effect" and "Title" in el.get("name", ""):
                title_ref = el.get("id", "")
                break

    if not title_ref:
        # Add a Basic Title effect resource
        resources = mod.root.find("resources")
        if resources is None:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                "FCPXML resources element not found",
            )
        effect = ET.SubElement(resources, "effect")
        title_ref = "r_title"
        effect.set("id", title_ref)
        effect.set("name", "Basic Title")
        effect.set("uid", ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti")

    spine = mod.root.find(".//spine")
    if spine is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "Timeline spine not found",
        )

    title_el = ET.Element("title")
    title_el.set("ref", title_ref)
    title_el.set("name", text)
    title_el.set("duration", duration)
    title_el.set("role", "Titles")

    used_ids = {element.get("id") for element in mod.root.iter()}
    style_id = "ts_title"
    style_suffix = 2
    while style_id in used_ids:
        style_id = f"ts_title_{style_suffix}"
        style_suffix += 1
    text_el = ET.SubElement(title_el, "text")
    text_style = ET.SubElement(text_el, "text-style", {"ref": style_id})
    text_style.text = text
    style_def = ET.SubElement(title_el, "text-style-def", {"id": style_id})
    ET.SubElement(style_def, "text-style", {
        "font": "Helvetica",
        "fontSize": "63",
        "fontFace": "Regular",
        "fontColor": "1 1 1 1",
        "alignment": "center",
    })

    if position == "start":
        spine.insert(0, title_el)
    elif position == "end":
        spine.append(title_el)
    else:
        clip_el = mod._find_clip_by_name(position)
        if clip_el is None:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                f"Clip '{position}' not found",
            )
        parent = mod._find_parent(clip_el)
        if parent is None:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                f"Parent for clip '{position}' not found",
            )
        children = list(parent)
        idx = children.index(clip_el)
        parent.insert(idx + 1, title_el)

    # Recalculate offsets
    mod._recalculate_offsets(spine)
    mod._sync_primary_sequence_duration(title_el)

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed_spine = root.find(".//spine")
    if committed_spine is None:
        raise RuntimeError("Committed FCPXML is missing its timeline spine")
    committed_title = next(
        (
            candidate
            for candidate in committed_spine.findall("title")
            if candidate.get("name") == text
            and candidate.get("duration") == duration
            and candidate.get("ref") == title_ref
            and candidate.find("text/text-style") is not None
            and candidate.find("text/text-style").text == (text or None)
            and candidate.find("text/text-style").get("ref") == style_id
            and candidate.find("text-style-def").get("id") == style_id
        ),
        None,
    )
    if committed_title is None:
        raise RuntimeError("Committed FCPXML is missing the added title")
    children = list(committed_spine)
    title_index = children.index(committed_title)
    if position == "start":
        positioned = title_index == 0
    elif position == "end":
        positioned = title_index == len(children) - 1
    else:
        positioned = (
            title_index > 0
            and children[title_index - 1].get("name") == position
        )
    if not positioned:
        raise RuntimeError(
            "Committed FCPXML title is not in the requested position"
        )
    text_result = f"Title '{text}' added. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text_result,
        structured=TimelineElementMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            element=TimelineElementMutationRecord(
                kind="title",
                name=committed_title.get("name", ""),
                ref=committed_title.get("ref", ""),
                position=position,
                source=None,
                lane=int(committed_title.get("lane", "0")),
                offset=committed_title.get("offset", ""),
                start=committed_title.get("start"),
                duration=committed_title.get("duration", ""),
                role=committed_title.get("role", ""),
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TimelineElementMutationResult,
)
def fcpxml_add_audio(
    path: str,
    audio_src: str,
    name: str = "",
    duration: str = "",
    position: str = "end",
    output_path: str = "",
) -> ToolOutcome[TimelineElementMutationResult]:
    """Add an audio clip to the timeline.

    Args:
        path: Path to .fcpxml file
        audio_src: Path to audio file
        name: Clip name (defaults to filename)
        duration: Duration in FCPXML time (defaults to asset duration)
        position: "start", "end", or clip name to insert after
        output_path: Output file path
    """
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    audio_path = _resolve_input(audio_src)
    if duration:
        _parse_time(duration, "duration")

    if not name:
        name = audio_path.stem

    # Add asset resource
    resources = mod.root.find("resources")
    if resources is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "FCPXML resources element not found",
        )
    asset_id = f"r_audio_{name.replace(' ', '_')}"
    asset = ET.SubElement(resources, "asset")
    asset.set("id", asset_id)
    asset.set("name", name)
    asset.set("src", f"file://{audio_path}")
    asset.set("hasVideo", "0")
    asset.set("hasAudio", "1")
    if duration:
        asset.set("duration", duration)

    spine = mod.root.find(".//spine")
    if spine is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "Timeline spine not found",
        )

    clip = ET.Element("asset-clip")
    clip.set("ref", asset_id)
    clip.set("name", name)
    clip.set("start", "0s")
    clip.set("duration", duration or "0s")
    clip.set("role", "Music")

    if position == "start":
        spine.insert(0, clip)
    elif position == "end":
        spine.append(clip)
    else:
        target = mod._find_clip_by_name(position)
        if target is None:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                f"Clip '{position}' not found",
            )
        parent = mod._find_parent(target)
        if parent is None:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                f"Parent for clip '{position}' not found",
            )
        parent.insert(list(parent).index(target) + 1, clip)

    mod._recalculate_offsets(spine)
    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed_spine = root.find(".//spine")
    if committed_spine is None:
        raise RuntimeError("Committed FCPXML is missing its timeline spine")
    committed_clip = next(
        (
            candidate
            for candidate in committed_spine.findall("asset-clip")
            if candidate.get("name") == name
            and candidate.get("ref") == asset_id
            and candidate.get("duration") == (duration or "0s")
        ),
        None,
    )
    committed_asset = next(
        (
            candidate
            for candidate in root.iter("asset")
            if candidate.get("id") == asset_id
            and candidate.get("name") == name
            and candidate.get("src") == f"file://{audio_path}"
        ),
        None,
    )
    if committed_clip is None or committed_asset is None:
        raise RuntimeError("Committed FCPXML is missing the added audio")
    children = list(committed_spine)
    clip_index = children.index(committed_clip)
    if position == "start":
        positioned = clip_index == 0
    elif position == "end":
        positioned = clip_index == len(children) - 1
    else:
        positioned = (
            clip_index > 0
            and children[clip_index - 1].get("name") == position
        )
    if not positioned:
        raise RuntimeError(
            "Committed FCPXML audio is not in the requested position"
        )
    text_result = f"Audio '{name}' added. Saved to: {receipt.destination}"
    return ToolOutcome(
        text=text_result,
        structured=TimelineElementMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            element=TimelineElementMutationRecord(
                kind="audio",
                name=committed_clip.get("name", ""),
                ref=committed_clip.get("ref", ""),
                position=position,
                source=str(audio_path),
                lane=int(committed_clip.get("lane", "0")),
                offset=committed_clip.get("offset", ""),
                start=committed_clip.get("start"),
                duration=committed_clip.get("duration", ""),
                role=committed_clip.get("role", ""),
            ),
        ),
    )


def _parameter_records(element: ET.Element) -> list[TemplateParamRecord]:
    return [
        TemplateParamRecord(name=spec.name, key=spec.key, value=spec.value)
        for spec in composition.param_specs_of(element)
    ]


def _committed_clip(
    root: ET.Element,
    name: str,
    occurrence: int,
) -> ET.Element:
    return _committed_named(root, name, occurrence, composition.VISUAL_CLIP_TAGS)


def _committed_named(
    root: ET.Element,
    name: str,
    occurrence: int,
    supported: Collection[str],
) -> ET.Element:
    try:
        return composition.find_named_clip(
            root, name, occurrence=occurrence, supported=supported
        )
    except FCPMCPError as error:
        raise RuntimeError(
            f"Committed FCPXML is missing expected clip '{name}'"
        ) from error


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipTransformMutationResult,
)
def fcpxml_set_clip_transform(
    path: str,
    clip_name: str,
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    rotation: float = 0.0,
    anchor_x: float = 0.0,
    anchor_y: float = 0.0,
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ClipTransformMutationResult]:
    """Set (add or replace) the static Transform of a clip (<adjust-transform>).

    Units follow Apple's FCPXML reference: position and anchor are "x y"
    offsets from the frame centre as a percentage of the project frame
    HEIGHT (positive x = right, positive y = up). In a 1080x1920 project,
    position_y=-25 moves the clip centre 480 px down; in 1920x1080,
    position_x=10 moves it 108 px right. Anchor is assumed to use the same
    units. Scale is a multiplier (1 = 100%) applied after Final Cut's spatial
    conform (default "Fit"). Rotation is in degrees (counter-clockwise
    positive, as in the inspector). Replacing a transform discards its
    keyframed params (reported in the result).

    Args:
        path: Path to .fcpxml file
        clip_name: Name of an asset-clip, clip, ref-clip, sync-clip, title, or video (mc-clip is not transformable in FCPXML)
        position_x: Horizontal offset from centre, % of frame height
        position_y: Vertical offset from centre, % of frame height (up is positive)
        scale_x: Horizontal scale multiplier
        scale_y: Vertical scale multiplier
        rotation: Rotation in degrees
        anchor_x: Anchor point x, % of frame height
        anchor_y: Anchor point y, % of frame height
        occurrence: 1-based match index when several clips share clip_name (document order)
        output_path: Output file path
    """
    spec = compose_ops.parse_set_clip_transform(
        clip_name, position_x, position_y, scale_x, scale_y, rotation, anchor_x, anchor_y,
        occurrence,
    )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_set_clip_transform(mod.root, spec)
    previous = applied.previous
    expected = dict(applied.transform.attrib)
    discarded = (
        [param.get("name", "") for param in previous.findall("param")]
        if previous is not None
        else []
    )

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed = _committed_clip(root, clip_name, occurrence)
    committed_transforms = committed.findall("adjust-transform")
    if (
        len(committed_transforms) != 1
        or committed_transforms[0].attrib != expected
        or committed_transforms[0].findall("param")
    ):
        raise RuntimeError(
            "Committed FCPXML is missing the requested transform"
        )
    committed_transform = committed_transforms[0]
    return ToolOutcome(
        text=(
            f"Transform set on '{clip_name}'. Saved to: {receipt.destination}"
        ),
        structured=ClipTransformMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            transform=ClipTransformRecord(
                clip_name=clip_name,
                element_type=committed.tag,
                occurrence=occurrence,
                position=committed_transform.get("position", ""),
                scale=committed_transform.get("scale", ""),
                rotation=committed_transform.get("rotation", ""),
                anchor=committed_transform.get("anchor", ""),
                replaced=previous is not None,
                discarded_animated_params=discarded,
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=VideoEffectMutationResult,
)
def fcpxml_add_video_effect(
    path: str,
    clip_name: str,
    effect_name: str,
    effect_uid: str,
    params_json: str = "{}",
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[VideoEffectMutationResult]:
    """Apply a video effect to a clip (<filter-video> referencing an <effect> resource).

    The <effect> resource is reused when one with exactly effect_uid exists;
    otherwise it is added. effect_uid is passed through verbatim. Get it
    from fcp_search_motion_templates / fcp_list_motion_templates (Motion
    templates) or from an FCPXML Final Cut exported (fcpxml_list_effects).
    Forms Final Cut uses: built-in templates ".../Effects.localized/<...>.moef";
    templates in the user Motion Templates folder "~/Effects.localized/<...>.moef"
    (relative to that folder; third-party FxPlug plug-ins such as film looks
    usually ship this way, wrapping the plug-in); FxPlug filters used
    directly "FxPlug:<UUID>"; native filters such as "FFGaussianBlur".
    fcpxml_prepare_import accepts only factory ".../" uids (with
    .moti/.moef/.motr/.mopn suffixes) or native uids without "/" or ":";
    import other files with File > Import > XML.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of an asset-clip, clip, ref-clip, sync-clip, title, or video
        effect_name: Display name for the effect resource and filter
        effect_uid: Effect uid exactly as Final Cut writes it
        params_json: JSON object of parameter key -> value, or key -> {"value": ..., "name": ...} (keys from fcp_inspect_motion_template)
        occurrence: 1-based match index when several clips share clip_name (document order)
        output_path: Output file path
    """
    spec = compose_ops.parse_add_video_effect(
        clip_name, effect_name, effect_uid, params_json, occurrence
    )
    params = spec.params
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_add_video_effect(mod.root, spec)
    created = applied.created
    effect_ref = applied.effect.get("id", "")

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed = _committed_clip(root, clip_name, occurrence)
    committed_effect = next(
        (
            candidate
            for candidate in root.findall("resources/effect")
            if candidate.get("id") == effect_ref
            and candidate.get("uid") == effect_uid
        ),
        None,
    )
    filters = committed.findall("filter-video")
    if (
        committed_effect is None
        or not filters
        or filters[-1].get("ref") != effect_ref
        or composition.param_specs_of(filters[-1]) != params
    ):
        raise RuntimeError(
            "Committed FCPXML is missing the requested video effect"
        )
    return ToolOutcome(
        text=(
            f"Effect '{effect_name}' added to '{clip_name}'. "
            f"Saved to: {receipt.destination}"
        ),
        structured=VideoEffectMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            effect=VideoEffectRecord(
                clip_name=clip_name,
                element_type=committed.tag,
                occurrence=occurrence,
                effect_ref=effect_ref,
                effect_name=committed_effect.get("name", ""),
                effect_uid=effect_uid,
                resource_created=created,
                filter_count=len(filters),
                parameters=_parameter_records(filters[-1]),
            ),
        ),
    )


def _committed_connected(
    root: ET.Element,
    parent_index: int,
    expected: ET.Element,
) -> tuple[ET.Element, ET.Element]:
    spine = composition.primary_spine(root)
    children = list(spine)
    if parent_index >= len(children):
        raise RuntimeError("Committed FCPXML is missing the anchor clip")
    parent = children[parent_index]
    keys = ("ref", "name", "lane", "offset", "duration", "role")
    committed = next(
        (
            candidate
            for candidate in parent.findall(expected.tag)
            if all(candidate.get(key) == expected.get(key) for key in keys)
        ),
        None,
    )
    if committed is None:
        raise RuntimeError(
            "Committed FCPXML is missing the connected element"
        )
    return parent, committed


def _connected_record(
    kind: str,
    committed: ET.Element,
    parent: ET.Element,
    point: composition.ConnectionPoint,
    effect: ET.Element,
    created: bool,
    timeline_offset: str,
) -> ConnectedElementRecord:
    transform = committed.find("adjust-transform")
    return ConnectedElementRecord(
        kind=kind,
        element_type=committed.tag,
        name=committed.get("name", ""),
        ref=committed.get("ref", ""),
        effect_name=effect.get("name", ""),
        effect_uid=effect.get("uid", ""),
        resource_created=created,
        parent_name=parent.get("name", ""),
        parent_element_type=parent.tag,
        parent_offset=point.parent_offset.to_fcpxml(),
        parent_start=point.parent_start.to_fcpxml(),
        timeline_offset=timeline_offset,
        offset=committed.get("offset", ""),
        duration=committed.get("duration", ""),
        lane=int(committed.get("lane", "0")),
        role=committed.get("role", ""),
        parameters=_parameter_records(committed),
        has_text_element=committed.find("text") is not None,
        position=transform.get("position") if transform is not None else None,
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ConnectedElementMutationResult,
)
def fcpxml_add_connected_title(
    path: str,
    text: str,
    timeline_offset: str,
    duration: str,
    lane: int = 1,
    anchor_clip_name: str = "",
    title_name: str = "Basic Title",
    title_uid: str = ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti",
    font: str = "Helvetica",
    font_size: float = 63.0,
    font_face: str = "Bold",
    font_color: str = "1 1 1 1",
    alignment: str = "center",
    position_x: float = 0.0,
    position_y: float = 0.0,
    params_json: str = "{}",
    role: str = "Titles",
    anchor_occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ConnectedElementMutationResult]:
    """Connect a title to the primary storyline at a timeline time and lane.

    The title is anchored to the primary-storyline item covering
    timeline_offset (or to anchor_clip_name). timeline_offset uses the same
    time space as primary-storyline offsets (sequence time, including the
    sequence tcStart). The written offset is in the parent's local time:
    offset = parent.start + (timeline_offset - parent.offset). Retimed
    parents (timeMap) are rejected. position_x/position_y add an
    adjust-transform in % of frame height (see fcpxml_set_clip_transform).

    Text is written as <text>/<text-style> with the font settings below.
    For templates that publish their own text or style parameters, pass
    them in params_json using keys from fcp_inspect_motion_template; set
    text to "" to omit the <text> element entirely (the clip is then named
    after title_name).

    Args:
        path: Path to .fcpxml file
        text: Title text (also the clip name); "" omits the <text> element
        timeline_offset: Sequence time where the title starts (FCPXML time)
        duration: Title duration (FCPXML time)
        lane: Non-zero lane; positive is above the storyline, negative below
        anchor_clip_name: Optional primary-storyline clip to anchor to
        title_name: Title effect resource name
        title_uid: Title effect uid (Motion .moti template), reused when already present
        font: Font family
        font_size: Font size in points
        font_face: Font face (e.g. Regular, Bold)
        font_color: RGBA, space-separated 0-1 floats
        alignment: left, center, right, or justified
        position_x: Horizontal offset from centre, % of frame height
        position_y: Vertical offset from centre, % of frame height (up is positive)
        params_json: JSON object of parameter key -> value, or key -> {"value": ..., "name": ...}
        role: Title role
        anchor_occurrence: 1-based match index when several clips share anchor_clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_add_connected_title(
        text, timeline_offset, duration, lane, anchor_clip_name, title_name, title_uid,
        font, font_size, font_face, font_color, alignment, position_x, position_y,
        params_json, role, anchor_occurrence,
    )
    params = spec.placement.params
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_add_connected_title(mod.root, spec)
    point, parent_index, created = applied.point, applied.parent_index, applied.created
    style_id = applied.style_id
    expected = ET.Element(applied.element.tag, dict(applied.element.attrib))

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    parent, committed = _committed_connected(root, parent_index, expected)
    run = committed.find("text/text-style")
    style_def_el = committed.find("text-style-def")
    if text and (
        run is None
        or run.text != text
        or run.get("ref") != style_id
        or style_def_el is None
        or style_def_el.get("id") != style_id
    ):
        raise RuntimeError("Committed FCPXML title is missing its text")
    if not text and (run is not None or style_def_el is not None):
        raise RuntimeError("Committed FCPXML title has unexpected text")
    if composition.param_specs_of(committed) != params:
        raise RuntimeError("Committed FCPXML title is missing its parameters")
    committed_effect = next(
        el for el in root.findall("resources/effect")
        if el.get("id") == committed.get("ref")
    )
    return ToolOutcome(
        text=(
            f"Title '{text or title_name}' connected to '{parent.get('name', '')}' on lane "
            f"{lane}. Saved to: {receipt.destination}"
        ),
        structured=ConnectedElementMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            element=_connected_record(
                "title", committed, parent, point, committed_effect, created,
                timeline_offset,
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ConnectedElementMutationResult,
)
def fcpxml_add_connected_generator(
    path: str,
    generator_name: str,
    generator_uid: str,
    timeline_offset: str,
    duration: str,
    lane: int = 1,
    anchor_clip_name: str = "",
    params_json: str = "{}",
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    role: str = "",
    anchor_occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ConnectedElementMutationResult]:
    """Connect a generator (e.g. a Motion .motn template) at a timeline time and lane.

    FCPXML represents generators as <video ref="..."> pointing to an
    <effect> resource; the resource is reused when generator_uid already
    exists. Placement and offset math match fcpxml_add_connected_title:
    offset = parent.start + (timeline_offset - parent.offset), with
    timeline_offset in sequence time. Position is % of frame height.

    Args:
        path: Path to .fcpxml file
        generator_name: Generator display name (also the clip name)
        generator_uid: Effect uid exactly as Final Cut writes it (e.g. ".../Generators.localized/<...>.motn")
        timeline_offset: Sequence time where the generator starts (FCPXML time)
        duration: Generator duration (FCPXML time)
        lane: Non-zero lane; positive is above the storyline, negative below
        anchor_clip_name: Optional primary-storyline clip to anchor to
        params_json: JSON object of parameter key -> value, or key -> {"value": ..., "name": ...}
        position_x: Horizontal offset from centre, % of frame height
        position_y: Vertical offset from centre, % of frame height (up is positive)
        scale_x: Horizontal scale multiplier
        scale_y: Vertical scale multiplier
        role: Optional video role
        anchor_occurrence: 1-based match index when several clips share anchor_clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_add_connected_generator(
        generator_name, generator_uid, timeline_offset, duration, lane, anchor_clip_name,
        params_json, position_x, position_y, scale_x, scale_y, role, anchor_occurrence,
    )
    params = spec.placement.params
    lane = spec.placement.lane
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_add_connected_generator(mod.root, spec)
    point, parent_index, created = applied.point, applied.parent_index, applied.created
    expected = ET.Element(applied.element.tag, dict(applied.element.attrib))

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    parent, committed = _committed_connected(root, parent_index, expected)
    if composition.param_specs_of(committed) != params:
        raise RuntimeError(
            "Committed FCPXML generator is missing its parameters"
        )
    committed_effect = next(
        el for el in root.findall("resources/effect")
        if el.get("id") == committed.get("ref")
    )
    return ToolOutcome(
        text=(
            f"Generator '{generator_name}' connected to "
            f"'{parent.get('name', '')}' on lane {lane}. "
            f"Saved to: {receipt.destination}"
        ),
        structured=ConnectedElementMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            element=_connected_record(
                "generator", committed, parent, point, committed_effect,
                created, timeline_offset,
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TransformKeyframeMutationResult,
)
def fcpxml_add_transform_keyframes(
    path: str,
    clip_name: str,
    param: str,
    keyframes_json: str,
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[TransformKeyframeMutationResult]:
    """Keyframe a Transform parameter (position, scale, rotation, or anchor) on a clip.

    Writes <adjust-transform><param name=param><keyframeAnimation><keyframe/>
    as in Apple's FCPXML Animation reference, creating an identity
    adjust-transform when the clip has none and replacing any existing
    animation of the same param. Keyframe times are in the clip's LOCAL
    time: the clip's first frame is its start attribute (0s when absent), so
    for a clip with start="3600s" the first frame is "3600s" (per the DTD's
    local-timeline definition of start). Times outside start..start+duration
    are rejected. Values use the units of
    fcpxml_set_clip_transform (position/anchor in % of frame height).

    Args:
        path: Path to .fcpxml file
        clip_name: Name of an asset-clip, clip, ref-clip, sync-clip, title, or video
        param: position, scale, rotation, or anchor
        keyframes_json: JSON array of {"time": "<FCPXML time, clip-local>", "value": "x y" | [x, y] | number (rotation), "interp"?: "linear|ease|easeIn|easeOut", "curve"?: "linear|smooth"}
        occurrence: 1-based match index when several clips share clip_name (document order)
        output_path: Output file path
    """
    spec = compose_ops.parse_add_transform_keyframes(
        clip_name, param, keyframes_json, occurrence
    )
    specs = [keyframe.spec for keyframe in spec.keyframes]
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_add_transform_keyframes(mod.root, spec)
    transform_created, replaced = applied.transform_created, applied.replaced

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed = _committed_clip(root, clip_name, occurrence)
    committed_param = next(
        (
            candidate
            for candidate in committed.findall("adjust-transform/param")
            if candidate.get("name") == param
        ),
        None,
    )
    expected = [
        {
            "time": spec.time,
            "value": spec.value,
            "interp": spec.interp,
            **({"curve": spec.curve} if spec.curve is not None else {}),
        }
        for spec in specs
    ]
    if committed_param is None or [
        keyframe.attrib
        for keyframe in committed_param.findall("keyframeAnimation/keyframe")
    ] != expected:
        raise RuntimeError(
            "Committed FCPXML is missing the requested keyframes"
        )
    return ToolOutcome(
        text=(
            f"{len(specs)} {param} keyframes set on '{clip_name}'. "
            f"Saved to: {receipt.destination}"
        ),
        structured=TransformKeyframeMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            animation=TransformAnimationRecord(
                clip_name=clip_name,
                element_type=committed.tag,
                occurrence=occurrence,
                param=param,
                clip_start=committed.get("start") or "0s",
                clip_duration=committed.get("duration", ""),
                transform_created=transform_created,
                replaced=replaced,
                keyframes=[
                    TransformKeyframeRecord(
                        time=spec.time,
                        value=spec.value,
                        interp=spec.interp,
                        curve=spec.curve,
                    )
                    for spec in specs
                ],
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TransitionTemplateMutationResult,
)
def fcpxml_add_transition_template(
    path: str,
    after_clip_name: str,
    effect_name: str,
    effect_uid: str,
    duration: str = "30030/30000s",
    params_json: str = "{}",
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[TransitionTemplateMutationResult]:
    """Insert a transition from any Motion transition template or effect uid.

    Writes <transition name offset duration><filter-video ref=effect/>, the
    form Apple's DTD and transition reference define (the effect is named by
    a filter-video child, not a ref attribute). The <effect> resource is
    reused by exact uid. This tool centres the transition on the cut after
    after_clip_name (offset = cut - duration/2) and requires it to fit within
    half of each neighbouring clip; neighbouring clips are not changed, so
    Final Cut needs media handles for the overlap. (fcpxml_add_transition
    instead starts at the cut.)
    Find uids with fcp_search_motion_templates(category="Transitions") and
    parameter keys with fcp_inspect_motion_template.

    Args:
        path: Path to .fcpxml file
        after_clip_name: Storyline clip the transition follows
        effect_name: Transition name (also the effect resource name)
        effect_uid: Effect uid exactly as Final Cut writes it (e.g. ".../Transitions.localized/<...>.motr" or "~/Transitions.localized/<...>.motr")
        duration: Transition duration (FCPXML time)
        params_json: JSON object of parameter key -> value, or key -> {"value": ..., "name": ...}
        occurrence: 1-based match index when several clips share after_clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_add_transition_template(
        after_clip_name, effect_name, effect_uid, duration, params_json, occurrence
    )
    params = spec.params
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_add_transition_template(mod.root, spec)
    placement, created = applied.placement, applied.created
    expected_offset = placement.offset.to_fcpxml()
    effect_ref = applied.effect.get("id", "")

    receipt = _save_modifier_receipt(mod, output_path)
    root = _committed_root(receipt)
    committed_clip = _committed_named(
        root, after_clip_name, occurrence, composition.ANCHOR_PARENT_TAGS
    )
    committed_spine = next(
        (candidate for candidate in root.iter("spine") if committed_clip in list(candidate)),
        None,
    )
    siblings = list(committed_spine) if committed_spine is not None else []
    index = siblings.index(committed_clip) if committed_clip in siblings else -1
    transition = siblings[index + 1] if 0 <= index < len(siblings) - 1 else None
    filter_video = transition.find("filter-video") if transition is not None else None
    if (
        transition is None
        or transition.tag != "transition"
        or transition.get("offset") != expected_offset
        or transition.get("duration") != duration
        or filter_video is None
        or filter_video.get("ref") != effect_ref
        or composition.param_specs_of(filter_video) != params
    ):
        raise RuntimeError("Committed FCPXML is missing the added transition")
    committed_effect = next(
        el for el in root.findall("resources/effect") if el.get("id") == effect_ref
    )
    return ToolOutcome(
        text=(
            f"Transition '{effect_name}' added after '{after_clip_name}'. "
            f"Saved to: {receipt.destination}"
        ),
        structured=TransitionTemplateMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            transition=TransitionTemplateRecord(
                after_clip_name=after_clip_name,
                next_clip_name=siblings[index + 2].get("name", "")
                if index + 2 < len(siblings) else "",
                name=transition.get("name", ""),
                offset=expected_offset,
                cut=placement.cut.to_fcpxml(),
                duration=duration,
                effect_ref=effect_ref,
                effect_name=committed_effect.get("name", ""),
                effect_uid=effect_uid,
                resource_created=created,
                parameters=_parameter_records(filter_video),
            ),
        ),
    )


_BATCH_DETAIL_LIMIT = 100


def _batch_record(operation: compose_ops.BatchOperation, applied: Any) -> ComposeOperationRecord:
    spec = operation.spec
    if isinstance(applied, compose_ops.AppliedConnected):
        return ComposeOperationRecord(
            index=operation.index,
            op=operation.op,
            target=applied.element.get("name", ""),
            element_type=applied.element.tag,
            resource_created=applied.created,
        )
    if isinstance(applied, compose_ops.AppliedConnectedClip):
        return ComposeOperationRecord(
            index=operation.index,
            op=operation.op,
            target=applied.element.get("name", ""),
            element_type=applied.element.tag,
            resource_created=applied.created,
        )
    if isinstance(applied, (compose_ops.AppliedAdjustment, compose_ops.AppliedEffectParam)):
        return ComposeOperationRecord(
            index=operation.index,
            op=operation.op,
            target=spec.clip_name,
            element_type=(
                applied.element.tag
                if isinstance(applied, compose_ops.AppliedAdjustment)
                else "param"
            ),
            resource_created=None,
        )
    if isinstance(applied, compose_ops.AppliedCaptions):
        return ComposeOperationRecord(
            index=operation.index,
            op=operation.op,
            target=f"{len(applied.placed)} captions",
            element_type="caption",
            resource_created=None,
        )
    if isinstance(applied, compose_ops.AppliedTransition):
        target, element_type, created = spec.after_clip_name, "transition", applied.created
    elif isinstance(applied, compose_ops.AppliedEffect):
        target, element_type, created = spec.clip_name, "filter-video", applied.created
    elif isinstance(applied, compose_ops.AppliedKeyframes):
        target, element_type, created = spec.clip_name, "keyframeAnimation", None
    else:
        target, element_type, created = spec.clip_name, "adjust-transform", None
    return ComposeOperationRecord(
        index=operation.index,
        op=operation.op,
        target=target,
        element_type=element_type,
        resource_created=created,
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ComposeBatchResult,
)
def fcpxml_compose_batch(
    path: str,
    operations_json: str,
    output_path: str = "",
    stop_on_error: bool = True,
) -> ToolOutcome[ComposeBatchResult]:
    """Apply many composition operations to one document and commit once.

    operations_json is a JSON array of {"op": "<kind>", ...arguments}, where
    each kind takes the same arguments as its single tool without path and
    output_path: set_clip_transform, add_video_effect, add_connected_title,
    add_connected_generator, add_transform_keyframes, add_transition_template,
    and add_captions (with inline cues_json; subtitle files need
    fcpxml_add_captions).
    params_json and keyframes_json may be JSON strings or inline JSON values.
    Every operation is validated before the file is opened; operations then
    run in order on one in-memory document, so later operations see earlier
    results (e.g. an effect on a title added earlier in the batch). The
    document is validated and written once, atomically, with one receipt.

    With stop_on_error=true (default) the batch is all-or-nothing: the first
    failing operation aborts it with its index, op and error code, and
    nothing is written. With stop_on_error=false failed operations are
    skipped (each applies its lookups before mutating, so a failure leaves
    the document unchanged) and reported; the rest are committed.
    Limits: 5000 operations and 8 MiB of operations_json. The result lists
    totals plus the first 100 operation and failure records.

    Args:
        path: Path to .fcpxml file
        operations_json: JSON array of operations, e.g. [{"op": "add_connected_title", "text": "Hi", "timeline_offset": "0s", "duration": "2s"}]
        output_path: Output file path (must differ from path)
        stop_on_error: true = all-or-nothing; false = skip and report failing operations
    """
    if not isinstance(stop_on_error, bool):
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "stop_on_error must be a boolean")
    operations = compose_ops.parse_operations(operations_json, media_resolver=_media_info)
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    outcome = compose_ops.apply_operations(mod.root, operations, stop_on_error=stop_on_error)
    if not outcome.applied:
        raise FCPMCPError(
            ErrorCode.OPERATION_FAILED,
            "No operation could be applied; nothing was written",
            {"failures": [asdict(failure) for failure in outcome.failures[:_BATCH_DETAIL_LIMIT]]},
        )
    expected_sha256 = hashlib.sha256(mod.serialize()).hexdigest()
    receipt = _save_modifier_receipt(mod, output_path)
    if receipt.output_sha256 != expected_sha256:
        raise RuntimeError("Committed FCPXML differs from the composed document")
    records = [_batch_record(operation, applied) for operation, applied in outcome.applied]
    op_counts: dict[str, int] = {}
    for record in records:
        op_counts[record.op] = op_counts.get(record.op, 0) + 1
    failures = [
        ComposeFailureRecord(
            index=failure.index, op=failure.op, code=failure.code, message=failure.message
        )
        for failure in outcome.failures
    ]
    summary = f"{len(records)}/{len(operations)} operations applied"
    if failures:
        summary += f" ({len(failures)} skipped)"
    return ToolOutcome(
        text=f"{summary}. Saved to: {receipt.destination}",
        structured=ComposeBatchResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation_count=len(operations),
            applied_count=len(records),
            failed_count=len(failures),
            op_counts=op_counts,
            resources_created=sum(1 for record in records if record.resource_created),
            operations=records[:_BATCH_DETAIL_LIMIT],
            operations_truncated=len(records) > _BATCH_DETAIL_LIMIT,
            failures=failures[:_BATCH_DETAIL_LIMIT],
            failures_truncated=len(failures) > _BATCH_DETAIL_LIMIT,
        ),
    )


def _read_subtitle_source(source_path: str) -> list[captions.Cue]:
    source = _resolve_input(source_path, suffixes={".srt", ".vtt"})
    if source.stat().st_size > captions.MAX_SOURCE_BYTES:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"Subtitle file exceeds {captions.MAX_SOURCE_BYTES} bytes",
        )
    try:
        content = source.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS, "Subtitle file must be UTF-8 text"
        ) from error
    return captions.parse_subtitles(content)


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=CaptionsMutationResult,
)
def fcpxml_add_captions(
    path: str,
    source_path: str = "",
    cues_json: str = "",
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
    output_path: str = "",
) -> ToolOutcome[CaptionsMutationResult]:
    """Add native Final Cut captions (<caption>) from an SRT/WebVTT file or inline cues.

    Captions land in Final Cut's caption roles (toggle, edit, and export as
    captions), not as titles. The role is "<iTT|SRT>?captionFormat=<ITT|SRT>
    .<language>". iTT captions honour placement (bottom, top, left, right);
    style attributes are written only when set. Cue times are relative to the
    start of the sequence (first frame = 0 regardless of tcStart); each
    caption is anchored to the storyline clip covering its start (offset in
    that clip's local time) and may run past that clip's end.

    Re-chunking (max_words / max_chars > 0): each cue is split at word
    boundaries into blocks within both limits (a longer single word stays
    whole), and its time is shared in proportion to each block's character
    count (spaces excluded). Boundaries are then snapped to the sequence
    frame grid (at least one frame each). min_duration extends short
    captions up to the next caption's start, never overlapping it.
    Limits: 10000 cues, 5 MiB subtitle files.

    Args:
        path: Path to .fcpxml file
        source_path: .srt or .vtt file (UTF-8); give this or cues_json
        cues_json: JSON array of {"start", "end", "text"}; times as FCPXML time ("12/5s") or HH:MM:SS,mmm
        caption_format: itt (supports placement) or srt
        language: Language tag, e.g. en or pt-BR
        max_words: Maximum words per caption after re-chunking (0 = keep cues)
        max_chars: Maximum characters per caption after re-chunking (0 = keep cues)
        min_duration: Minimum caption duration (FCPXML time), e.g. "1s"
        placement: itt placement: bottom, top, left, or right
        font: Optional font family
        font_size: Optional font size (0 = Final Cut default)
        font_color: Optional RGBA, space-separated 0-1 floats
        background_color: Optional RGBA background
        bold: Bold text
        italic: Italic text
        lane: Non-zero lane for the caption elements
        role_name: Optional caption role name (default iTT or SRT)
        output_path: Output file path
    """
    if bool(source_path) == bool(cues_json):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Give exactly one of source_path or cues_json",
        )
    cues = (
        _read_subtitle_source(source_path)
        if source_path
        else captions.parse_cues_json(cues_json)
    )
    spec = compose_ops.captions_spec(
        cues, caption_format, language, max_words, max_chars, min_duration, placement,
        font, font_size, font_color, background_color, bold, italic, lane, role_name,
    )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.apply_add_captions(mod.root, spec)
    expected_sha256 = hashlib.sha256(mod.serialize()).hexdigest()
    receipt = _save_modifier_receipt(mod, output_path)
    if receipt.output_sha256 != expected_sha256:
        raise RuntimeError("Committed FCPXML differs from the captioned document")
    records = [
        CaptionRecord(
            index=index,
            text=item.cue.text,
            start=item.cue.start.to_fcpxml(),
            duration=item.element.get("duration", ""),
            parent_name=item.parent.get("name", ""),
            parent_element_type=item.parent.tag,
            offset=item.element.get("offset", ""),
        )
        for index, item in enumerate(applied.placed)
    ]
    count = len(records)
    return ToolOutcome(
        text=(
            f"{count} captions added ({spec.style.role}). "
            f"Saved to: {receipt.destination}"
        ),
        structured=CaptionsMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            caption_format=spec.style.caption_format,
            role=spec.style.role,
            language=spec.style.language,
            source_cue_count=applied.source_cue_count,
            caption_count=count,
            parent_count=len({id(item.parent) for item in applied.placed}),
            captions=records[:_BATCH_DETAIL_LIMIT],
            captions_truncated=count > _BATCH_DETAIL_LIMIT,
        ),
    )


def _commit_operation(
    path: str, output_path: str, op: str, spec: Any
) -> tuple[FCPXMLTransactionReceipt, Any]:
    """Apply one compose operation and commit, verifying the committed bytes."""
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    applied = compose_ops.OPERATIONS[op].apply(mod.root, spec)
    expected_sha256 = hashlib.sha256(mod.serialize()).hexdigest()
    receipt = _save_modifier_receipt(mod, output_path)
    if receipt.output_sha256 != expected_sha256:
        raise RuntimeError("Committed FCPXML differs from the edited document")
    return receipt, applied


def _adjustment_result(
    receipt: FCPXMLTransactionReceipt,
    operation: str,
    spec: Any,
    applied: Any,
    keyframe_count: int,
) -> ToolOutcome[ClipAdjustmentMutationResult]:
    element = (
        applied.element
        if isinstance(applied, compose_ops.AppliedAdjustment)
        else applied.filter_video
    )
    return ToolOutcome(
        text=(
            f"{operation.replace('_', ' ').capitalize()} set on '{spec.clip_name}'. "
            f"Saved to: {receipt.destination}"
        ),
        structured=ClipAdjustmentMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation=operation,
            clip_name=spec.clip_name,
            element_type=applied.clip.tag,
            occurrence=spec.occurrence,
            adjustment=element.tag,
            attributes=dict(element.attrib),
            replaced=applied.replaced,
            keyframe_count=keyframe_count,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ConnectedMediaMutationResult,
)
def fcpxml_add_connected_clip(
    path: str,
    media_path: str,
    timeline_offset: str,
    duration: str,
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
    output_path: str = "",
) -> ToolOutcome[ConnectedMediaMutationResult]:
    """Connect a video, still image, or audio file above or below the storyline.

    For B-roll, screenshots/stills and sound effects or music. The file is
    probed with ffprobe (inside the allowed roots) and gets one asset, reused
    when the same file is already in the document; rotated phone video gets
    its displayed size (confirmed live). Video and audio files become
    <asset-clip>; still images become <video> (asset duration 0s, any clip
    duration). Use a negative lane for audio (music, effects) and a positive
    lane for picture. Placement matches the other connected tools: the clip
    anchors to the storyline item covering timeline_offset (sequence time)
    with offset = parent.start + (timeline_offset - parent.offset).
    source_start is the time inside the file where the clip starts.

    Args:
        path: Path to .fcpxml file
        media_path: Video, image, or audio file
        timeline_offset: Sequence time where the clip starts (FCPXML time)
        duration: Clip duration (FCPXML time)
        source_start: Start inside the media (FCPXML time, default 0s)
        lane: Non-zero lane (positive above, negative below)
        anchor_clip_name: Optional storyline clip to anchor to
        name: Clip name (default: file name)
        role: Optional role (videoRole/audioRole/role as the element allows)
        position_x: Horizontal offset, % of frame height (picture only)
        position_y: Vertical offset, % of frame height (picture only)
        scale_x: Horizontal scale (picture only)
        scale_y: Vertical scale (picture only)
        gain_db: Optional clip volume in dB (files with audio)
        output_path: Output file path
    """
    spec = compose_ops.parse_add_connected_clip(
        media_path, timeline_offset, duration, _media_info, source_start, lane,
        anchor_clip_name, name, role, position_x, position_y, scale_x, scale_y, gain_db,
    )
    receipt, applied = _commit_operation(path, output_path, "add_connected_clip", spec)
    element = applied.element
    return ToolOutcome(
        text=(
            f"'{element.get('name', '')}' connected to '{applied.point.parent.get('name', '')}' "
            f"on lane {element.get('lane', '')}. Saved to: {receipt.destination}"
        ),
        structured=ConnectedMediaMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            name=element.get("name", ""),
            element_type=element.tag,
            asset_id=applied.asset_id,
            asset_created=applied.created,
            parent_name=applied.point.parent.get("name", ""),
            offset=element.get("offset", ""),
            duration=element.get("duration", ""),
            lane=int(element.get("lane", "0")),
            is_still=spec.media.is_still,
            has_video=spec.media.has_video,
            has_audio=spec.media.has_audio,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipAdjustmentMutationResult,
)
def fcpxml_set_clip_volume(
    path: str,
    clip_name: str,
    gain_db: float = 0.0,
    keyframes_json: str = "",
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ClipAdjustmentMutationResult]:
    """Set a clip's volume (<adjust-volume amount="NdB">), optionally keyframed.

    Keyframes animate the amount, e.g. to duck music under speech:
    [{"time": "<clip-local time>", "value": -18}, ...] with values in dB
    (numbers or "-18dB"); written as <param name="amount"><keyframeAnimation>.
    Times are clip-local like fcpxml_add_transform_keyframes. Replaces any
    existing adjust-volume.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of an asset-clip, clip, ref-clip, sync-clip, mc-clip, or audio
        gain_db: Static volume in dB (0 = unchanged level)
        keyframes_json: Optional JSON array of {"time", "value" (dB), "interp"?, "curve"?}
        occurrence: 1-based match index when several clips share clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_set_clip_volume(clip_name, gain_db, keyframes_json, occurrence)
    receipt, applied = _commit_operation(path, output_path, "set_clip_volume", spec)
    return _adjustment_result(receipt, "volume", spec, applied, len(spec.keyframes))


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipAdjustmentMutationResult,
)
def fcpxml_set_clip_crop(
    path: str,
    clip_name: str,
    left: float = 0.0,
    right: float = 0.0,
    top: float = 0.0,
    bottom: float = 0.0,
    mode: str = "trim",
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ClipAdjustmentMutationResult]:
    """Crop a clip (<adjust-crop mode> with <trim-rect> or <crop-rect>).

    mode "trim" cuts the edges away and leaves the frame in place; "crop"
    also scales the remaining picture to fill the frame (Final Cut's Trim and
    Crop modes). Edge values are a percentage of the original frame height,
    as the FCPXML DTD defines for these rectangles. Replaces any existing
    adjust-crop.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of an asset-clip, clip, ref-clip, sync-clip, title, or video
        left: Left edge, % of frame height
        right: Right edge, % of frame height
        top: Top edge, % of frame height
        bottom: Bottom edge, % of frame height
        mode: trim or crop
        occurrence: 1-based match index when several clips share clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_set_clip_crop(clip_name, left, right, top, bottom, mode, occurrence)
    receipt, applied = _commit_operation(path, output_path, "set_clip_crop", spec)
    return _adjustment_result(receipt, "crop", spec, applied, 0)


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipAdjustmentMutationResult,
)
def fcpxml_set_clip_blend(
    path: str,
    clip_name: str,
    opacity: float = 1.0,
    blend_mode: str = "",
    opacity_keyframes_json: str = "",
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ClipAdjustmentMutationResult]:
    """Set a clip's opacity and blend mode (<adjust-blend amount mode>), optionally keyframed.

    opacity is 0-1. blend_mode is written verbatim (empty = Normal); copy the
    value from a Final Cut export. opacity_keyframes_json animates the amount
    ([{"time": "<clip-local time>", "value": 0.5}, ...]) as
    <param name="amount"><keyframeAnimation>. Replaces any adjust-blend.

    Args:
        path: Path to .fcpxml file
        clip_name: Name of an asset-clip, clip, ref-clip, sync-clip, title, or video
        opacity: Opacity 0-1
        blend_mode: Optional blend mode as Final Cut writes it
        opacity_keyframes_json: Optional JSON array of {"time", "value" (0-1), "interp"?, "curve"?}
        occurrence: 1-based match index when several clips share clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_set_clip_blend(
        clip_name, opacity, blend_mode, opacity_keyframes_json, occurrence
    )
    receipt, applied = _commit_operation(path, output_path, "set_clip_blend", spec)
    return _adjustment_result(receipt, "blend", spec, applied, len(spec.keyframes))


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipAdjustmentMutationResult,
)
def fcpxml_add_effect_param_keyframes(
    path: str,
    clip_name: str,
    effect: str,
    param_key: str,
    keyframes_json: str,
    param_name: str = "",
    effect_occurrence: int = 1,
    occurrence: int = 1,
    output_path: str = "",
) -> ToolOutcome[ClipAdjustmentMutationResult]:
    """Keyframe a parameter of a video effect already on a clip.

    The effect is found by its filter name or its resource name/uid;
    param_key is the FCPXML key from fcp_inspect_motion_template (e.g.
    "9999/10003/10007/10119/59/63"). Writes <param name key><keyframeAnimation>
    inside that <filter-video>, replacing an existing param with the same key.
    Values are written verbatim (numbers or strings such as "0.5 0.25").
    Times are clip-local.

    Args:
        path: Path to .fcpxml file
        clip_name: Clip carrying the effect
        effect: Effect filter name, resource name, or uid
        param_key: FCPXML parameter key
        keyframes_json: JSON array of {"time", "value", "interp"?, "curve"?}
        param_name: Display name (default: the key)
        effect_occurrence: 1-based index when the clip has the effect more than once
        occurrence: 1-based match index when several clips share clip_name
        output_path: Output file path
    """
    spec = compose_ops.parse_add_effect_param_keyframes(
        clip_name, effect, param_key, keyframes_json, param_name, effect_occurrence, occurrence
    )
    receipt, applied = _commit_operation(path, output_path, "add_effect_param_keyframes", spec)
    return _adjustment_result(
        receipt, "effect_param_keyframes", spec, applied, len(spec.keyframes)
    )


# ============================================================================
# Category 4: FCPXML Generation (9 tools)
# ============================================================================

def _cut_list_text(cut_list_path: str, cut_list_json: str) -> str:
    if bool(cut_list_path) == bool(cut_list_json):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Give exactly one of cut_list_path or cut_list_json",
        )
    if cut_list_json:
        return cut_list_json
    source = _resolve_input(cut_list_path, suffixes={".json"})
    if source.stat().st_size > cut_list.MAX_CUT_LIST_BYTES:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"Cut list exceeds {cut_list.MAX_CUT_LIST_BYTES} bytes",
        )
    return source.read_text(encoding="utf-8-sig")


def _probe_cut_list_media(parsed: cut_list.CutList) -> dict[str, cut_list.MediaInfo]:
    used = {cut.source for cut in parsed.ranges} | {
        cut.video_source for cut in parsed.ranges if cut.video_source
    }
    return {
        source_id: _media_info(raw_path)
        for source_id, raw_path in parsed.sources.items()
        if source_id in used
    }


def _media_info(raw_path: str) -> cut_list.MediaInfo:
    """Probe a media file inside the allowed roots."""
    from .media.ffprobe import probe_file

    path = _resolve_input(raw_path)
    return cut_list.media_info_from_probe(path, probe_file(str(path)))


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=CutListProjectResult,
)
def fcpxml_create_from_cut_list(
    cut_list_path: str = "",
    cut_list_json: str = "",
    project_name: str = "Cut",
    event_name: str = "Cuts",
    format_name: str = "",
    width: int = 0,
    height: int = 0,
    frame_rate: str = "",
    output_path: str = "",
) -> ToolOutcome[CutListProjectResult]:
    """Build an editable project from source recordings and a cut list.

    Each range becomes a storyline clip that references the ORIGINAL source
    with start/duration (no rendering), so cuts can be extended or swapped
    in Final Cut. Cut list JSON:
    {"sources": {"<id>": "<media path>"},
     "ranges": [{"source": "<id>", "start": <seconds|FCPXML time>, "end": ...,
                 "name"?, "gain_db"?, "video_source"?, "note"?}],
     "output"?: {"width": int, "height": int}}.
    Other keys are ignored. The clip name is name, else id, else beat, else
    the first 40 characters of quote. note becomes the clip's <note>;
    gain_db an adjust-volume; video_source takes the picture from another
    source at the same source time (a <clip> with <video> and an anchored
    <audio>). Sources are probed with ffprobe (duration, frame rate, size,
    display rotation, start timecode) and must be inside the allowed roots.
    Boundaries snap to the source frame grid, durations to the sequence
    grid; clips are contiguous. Ends up to one frame past a source are
    clamped; later ends are errors. Sequence size: width/height arguments,
    else output, else the first source's displayed size (rotated phone
    footage counts as rotated). Frame rate: frame_rate ("29.97", "30",
    "30000/1001" or "1001/30000s"), else the first source's.
    Limits: 20000 ranges, 200 sources, 10 MiB of cut list JSON.

    Args:
        cut_list_path: Path to a .json cut list (give this or cut_list_json)
        cut_list_json: Cut list JSON text
        project_name: Project name
        event_name: Event name
        format_name: Optional sequence format name (default FFVideoFormatRateUndefined)
        width: Sequence width in pixels (0 = from output or first source)
        height: Sequence height in pixels (0 = from output or first source)
        frame_rate: Sequence frame rate (empty = first source's)
        output_path: Where to save (default: <project_name>.fcpxml in the output folder)
    """
    for label, value in (("width", width), ("height", height)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, f"{label} must be >= 0")
    if bool(width) != bool(height):
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "Give both width and height, or neither")
    if not project_name.strip() or not event_name.strip():
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "project_name and event_name are required")
    frame = cut_list.parse_frame_rate(frame_rate) if frame_rate else None
    parsed = cut_list.parse_cut_list(_cut_list_text(cut_list_path, cut_list_json))
    media = _probe_cut_list_media(parsed)
    document = cut_list.build_document(
        parsed, media, project_name=project_name, event_name=event_name,
        format_name=format_name, width=width, height=height, frame_duration=frame,
    )
    ET.indent(document.root, space="    ")
    xml_text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
        + ET.tostring(document.root, encoding="unicode")
        + "\n"
    )
    destination = _resolve_output(
        output_path, default_name=f"{project_name}.fcpxml", suffixes={".fcpxml"}
    )
    receipt = commit_fcpxml(
        source=None,
        destination=destination,
        xml_text=xml_text,
        event_format=CONFIG.log_format,
        operation="cut_list_save",
    )
    if receipt.output_sha256 != hashlib.sha256(xml_text.encode("utf-8")).hexdigest():
        raise RuntimeError("Committed FCPXML differs from the built project")
    sources = [
        CutListSourceRecord(
            id=source_id,
            path=str(info.path),
            asset_id=document.asset_ids[source_id],
            duration=RationalTime(info.duration.numerator, info.duration.denominator).to_fcpxml(),
            frame_duration=RationalTime(
                info.frame_duration.numerator, info.frame_duration.denominator
            ).to_fcpxml(),
            width=info.width,
            height=info.height,
            coded_width=info.coded_width,
            coded_height=info.coded_height,
            rotation=info.rotation,
            timecode_start=RationalTime(
                info.timecode_start.numerator, info.timecode_start.denominator
            ).to_fcpxml(),
            has_video=info.has_video,
            has_audio=info.has_audio,
        )
        for source_id, info in media.items()
    ]
    clips = [
        CutListClipRecord(
            index=item.range.index,
            name=item.range.name,
            source=item.range.source,
            video_source=item.range.video_source,
            element_type=item.element.tag,
            offset=item.offset.to_fcpxml(),
            start=item.start.to_fcpxml(),
            duration=item.duration.to_fcpxml(),
            gain_db=item.range.gain_db,
        )
        for item in document.placed
    ]
    frame_text = RationalTime(
        document.sequence_frame.numerator, document.sequence_frame.denominator
    ).to_fcpxml()
    return ToolOutcome(
        text=(
            f"Project '{project_name}' built from {len(clips)} ranges "
            f"({document.width}x{document.height}, {document.duration.to_fcpxml()}). "
            f"Saved to: {receipt.destination}"
        ),
        structured=CutListProjectResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            project_name=project_name,
            event_name=event_name,
            width=document.width,
            height=document.height,
            frame_duration=frame_text,
            sequence_duration=document.duration.to_fcpxml(),
            range_count=len(clips),
            sources=sources,
            clips=clips[:_BATCH_DETAIL_LIMIT],
            clips_truncated=len(clips) > _BATCH_DETAIL_LIMIT,
        ),
    )



@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=FCPXMLGenerationResult,
)
def fcpxml_create_project(
    name: str = "Untitled Project",
    format_name: str = "FFVideoFormat1080p2997",
    width: int = 1920,
    height: int = 1080,
    frame_duration: str = "1001/30000s",
    event_name: str = "Default Event",
    output_path: str = "",
) -> ToolOutcome[FCPXMLGenerationResult]:
    """Create a new empty FCPXML project file.

    Args:
        name: Project name
        format_name: Video format (e.g., FFVideoFormat1080p2997, FFVideoFormat4Kp24)
        width: Frame width
        height: Frame height
        frame_duration: Frame duration in FCPXML time
        event_name: Event name
        output_path: Where to save (default: ~/Movies/<name>.fcpxml)
    """
    _parse_time(frame_duration, "frame_duration")
    gen = FCPXMLGenerator()
    fmt_ref = gen.add_format(name=format_name, width=width, height=height,
                              frame_duration=frame_duration)
    gen.create_project(name=name, format_ref=fmt_ref, event_name=event_name)

    receipt, structured = _save_generation_result(
        gen,
        output_path,
        default_name=f"{name}.fcpxml",
    )
    return ToolOutcome(
        text=f"Project created: {receipt.destination}",
        structured=structured,
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=FCPXMLGenerationResult,
)
def fcpxml_create_timeline(
    clips_json: str,
    project_name: str = "Generated Timeline",
    format_name: str = "FFVideoFormat1080p2997",
    event_name: str = "Generated",
    output_path: str = "",
) -> ToolOutcome[FCPXMLGenerationResult]:
    """Build a timeline from a list of clip definitions.

    Args:
        clips_json: JSON array of clips, each: {"src": "/path/to/file.mov", "name"?: str, "duration": "FCPXML_time", "start"?: str, "asset_duration"?: "full_source_FCPXML_time", "role"?: str}
        project_name: Project name
        format_name: Video format name
        event_name: Event name
        output_path: Where to save
    """
    clips = _resolve_clip_sources(
        _load_json_list(clips_json, "clips_json")
    )
    gen = FCPXMLGenerator()
    try:
        gen.build_timeline_from_clips(
            clips,
            project_name=project_name,
            format_name=format_name,
            event_name=event_name,
        )
    except ValueError as error:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            str(error),
        ) from error
    receipt, structured = _save_generation_result(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
    )
    return ToolOutcome(
        text=(
            f"Timeline created with {structured.selected_clip_count} clips: "
            f"{receipt.destination}"
        ),
        structured=structured,
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=FCPXMLGenerationResult,
)
def fcpxml_auto_rough_cut(
    clips_json: str,
    target_duration: str = "",
    max_clip_duration: str = "150150/30000s",
    transition_duration: str = "",
    project_name: str = "Rough Cut",
    output_path: str = "",
) -> ToolOutcome[FCPXMLGenerationResult]:
    """Auto-assemble clips into a rough cut timeline.

    Args:
        clips_json: JSON array of clips: [{"src": str, "name"?: str, "duration": str}, ...]
        target_duration: Target total duration (optional — uses all clips if empty)
        max_clip_duration: Maximum clip duration (trims longer clips)
        transition_duration: If set, adds transitions between clips
        project_name: Project name
        output_path: Where to save
    """
    clips = _resolve_clip_sources(
        _load_json_list(clips_json, "clips_json")
    )
    gen = FCPXMLGenerator()
    fmt_ref = gen.add_format()

    max_dur = (
        _parse_time(max_clip_duration, "max_clip_duration")
        if max_clip_duration
        else None
    )
    target = (
        _parse_time(target_duration, "target_duration")
        if target_duration
        else None
    )

    trans_ref = ""
    if transition_duration:
        trans_ref = gen.add_effect("Cross Dissolve")

    # Register assets
    asset_refs = {}
    for clip_def in clips:
        src = clip_def["src"]
        if src not in asset_refs:
            asset_refs[src] = gen.add_asset(src=src, name=clip_def.get("name"),
                                              duration=clip_def.get("duration", "0s"),
                                              format_ref=fmt_ref)

    spine = gen.create_project(name=project_name, format_ref=fmt_ref,
                                event_name="Rough Cut")

    running_total = RationalTime.zero()
    for clip_def in clips:
        clip_dur = _parse_time(
            str(clip_def["duration"]),
            "clip duration",
        )
        if max_dur and clip_dur > max_dur:
            clip_dur = max_dur

        if target and running_total + clip_dur > target:
            remaining = target - running_total
            if remaining.is_zero or remaining.numerator < 0:
                break
            clip_dur = remaining

        gen.add_clip_to_spine(spine, asset_refs[clip_def["src"]],
                               name=clip_def.get("name", ""),
                               duration=clip_dur.to_fcpxml(),
                               role=clip_def.get("role", ""))

        if transition_duration and running_total.numerator > 0:
            gen.add_transition(spine, duration=transition_duration,
                                effect_ref=trans_ref)

        running_total = running_total + clip_dur

    receipt, structured = _save_generation_result(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
    )
    return ToolOutcome(
        text=(
            "Rough cut created "
            f"({structured.target_duration_seconds:.1f}s): "
            f"{receipt.destination}"
        ),
        structured=structured,
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=FCPXMLGenerationResult,
)
def fcpxml_generate_montage(
    clips_json: str,
    clip_duration: str = "90090/30000s",
    transition_duration: str = "30030/30000s",
    project_name: str = "Montage",
    output_path: str = "",
) -> ToolOutcome[FCPXMLGenerationResult]:
    """Generate a montage/highlight reel with uniform clip durations and transitions.

    Args:
        clips_json: JSON array of clips: [{"src": str, "name"?: str, "duration": str}, ...]
        clip_duration: Duration for each clip in the montage
        transition_duration: Transition duration between clips
        project_name: Project name
        output_path: Where to save
    """
    clips = _resolve_clip_sources(
        _load_json_list(clips_json, "clips_json")
    )
    _parse_time(clip_duration, "clip_duration")
    _parse_time(transition_duration, "transition_duration")
    gen = FCPXMLGenerator()
    fmt_ref = gen.add_format()
    trans_ref = gen.add_effect("Cross Dissolve")

    asset_refs = {}
    for clip_def in clips:
        src = clip_def["src"]
        if src not in asset_refs:
            asset_refs[src] = gen.add_asset(src=src, name=clip_def.get("name"),
                                              duration=clip_def.get("duration", "0s"),
                                              format_ref=fmt_ref)

    spine = gen.create_project(name=project_name, format_ref=fmt_ref,
                                event_name="Montage")

    for i, clip_def in enumerate(clips):
        gen.add_clip_to_spine(spine, asset_refs[clip_def["src"]],
                               name=clip_def.get("name", f"Shot {i+1}"),
                               duration=clip_duration)
        if i < len(clips) - 1:
            gen.add_transition(spine, duration=transition_duration,
                                effect_ref=trans_ref)

    receipt, structured = _save_generation_result(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
    )
    return ToolOutcome(
        text=(
            f"Montage created ({structured.selected_clip_count} shots): "
            f"{receipt.destination}"
        ),
        structured=structured,
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=SubtitleImportResult,
)
def fcpxml_import_srt(
    path: str,
    srt_path: str,
    output_path: str = "",
) -> ToolOutcome[SubtitleImportResult]:
    """Convert SRT subtitles to title clips and add to timeline.

    Args:
        path: Path to .fcpxml file to add subtitles to
        srt_path: Path to .srt subtitle file
        output_path: Output file path
    """
    import re

    srt_file = _resolve_input(srt_path, suffixes={".srt"})
    content = srt_file.read_text(encoding="utf-8")

    # Parse SRT
    pattern = r"(\d+)\n(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})\n((?:.*(?:\n|$))*?)(?:\n|$)"
    subtitles = []
    for match in re.finditer(pattern, content):
        start_h, start_m, start_s, start_ms = int(match.group(2)), int(match.group(3)), int(match.group(4)), int(match.group(5))
        end_h, end_m, end_s, end_ms = int(match.group(6)), int(match.group(7)), int(match.group(8)), int(match.group(9))

        start_total = start_h * 3600 + start_m * 60 + start_s + start_ms / 1000
        end_total = end_h * 3600 + end_m * 60 + end_s + end_ms / 1000
        text = match.group(10).strip()

        subtitles.append({
            "start": RationalTime.from_seconds(start_total, 30000),
            "duration": RationalTime.from_seconds(end_total - start_total, 30000),
            "text": text,
        })

    if not subtitles:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "SRT file contains no parseable subtitles",
        )

    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    import xml.etree.ElementTree as ET
    prior_subtitle_count = len(
        mod.root.findall(".//title[@role='Titles.Subtitle']")
    )

    # Find or create title effect
    title_ref = ""
    resources = mod.root.find("resources")
    if resources is not None:
        for el in resources:
            if el.tag == "effect" and "Title" in el.get("name", ""):
                title_ref = el.get("id", "")
                break
    if not title_ref:
        resources = mod.root.find("resources")
        effect = ET.SubElement(resources, "effect")
        title_ref = "r_subtitle"
        effect.set("id", title_ref)
        effect.set("name", "Basic Title")
        effect.set("uid", compose_ops.DEFAULT_TITLE_UID)  # required by the DTD

    # Add subtitle clips as connected clips to the first spine clip
    spine = mod.root.find(".//spine")
    if spine is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "Timeline spine not found",
        )

    first_clip = None
    for child in spine:
        if child.tag not in ("transition",):
            first_clip = child
            break

    if first_clip is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "Timeline contains no clip to anchor subtitles",
        )

    for sub in subtitles:
        title_el = ET.SubElement(first_clip, "title")
        title_el.set("ref", title_ref)
        title_el.set("name", sub["text"][:30])
        title_el.set("offset", sub["start"].to_fcpxml())
        title_el.set("duration", sub["duration"].to_fcpxml())
        title_el.set("lane", "1")
        title_el.set("role", "Titles.Subtitle")

        param = ET.SubElement(title_el, "param")
        param.set("name", "Text")
        param.set("key", "Text")
        param.set("value", sub["text"])

    cue_count = len(subtitles)

    def validate_subtitle_delta(candidate: Path) -> None:
        candidate_count = len(
            ET.parse(candidate).getroot().findall(
                ".//title[@role='Titles.Subtitle']"
            )
        )
        if candidate_count - prior_subtitle_count != cue_count:
            _raise_validation_failure(
                "Subtitle import count does not match its candidate output"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_subtitle_delta,
    )
    return ToolOutcome(
        text=(
            f"{cue_count} subtitles added. Saved to: "
            f"{receipt.destination}"
        ),
        structured=SubtitleImportResult(
            cue_count=cue_count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=EDLImportResult,
)
def fcpxml_import_edl(
    edl_path: str,
    media_dir: str = "",
    project_name: str = "EDL Import",
    output_path: str = "",
) -> ToolOutcome[EDLImportResult]:
    """Convert an EDL (Edit Decision List) to FCPXML.

    Args:
        edl_path: Path to .edl file
        media_dir: Directory containing media files (for resolving reel names)
        project_name: Project name
        output_path: Where to save
    """
    edl_file = _resolve_input(edl_path, suffixes={".edl"})
    media_path = (
        _resolve_input(media_dir, kind="dir")
        if media_dir
        else None
    )
    lines = edl_file.read_text().splitlines()
    gen = FCPXMLGenerator()
    fmt_ref = gen.add_format()
    spine = gen.create_project(name=project_name, format_ref=fmt_ref, event_name="EDL Import")

    clip_count = 0
    for line in lines:
        parts = line.split()
        if len(parts) >= 7 and parts[0].isdigit():
            reel = parts[1]
            # Try to find media file
            src = ""
            if media_path is not None:
                for ext in (".mov", ".mp4", ".mxf", ".avi"):
                    candidate = media_path / f"{reel}{ext}"
                    if candidate.exists():
                        src = str(candidate)
                        break
            if not src:
                src = f"/placeholder/{reel}.mov"

            # Parse timecodes (simplified — EDL TC format)
            src_in = parts[4] if len(parts) > 4 else "00:00:00:00"
            src_out = parts[5] if len(parts) > 5 else "00:00:01:00"

            # Approximate duration from timecodes
            duration = "90090/30000s"  # default 3 seconds

            asset_ref = gen.add_asset(src=src, name=reel, duration=duration, format_ref=fmt_ref)
            gen.add_clip_to_spine(spine, asset_ref, name=f"{reel}_edit{parts[0]}",
                                   duration=duration)
            clip_count += 1

    if clip_count == 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "EDL contains no parseable edit events",
        )
    event_count = 0

    def validate_edl_import(candidate: Path) -> None:
        nonlocal event_count
        event_count = len(
            ET.parse(candidate).getroot().findall(
                ".//spine/asset-clip"
            )
        )
        if event_count != clip_count:
            _raise_validation_failure(
                "EDL import event count does not match its candidate output"
            )

    receipt = _save_generator_receipt(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
        validate_candidate=validate_edl_import,
    )
    return ToolOutcome(
        text=f"EDL imported ({event_count} clips): {receipt.destination}",
        structured=EDLImportResult(
            event_count=event_count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=FCPXMLMutationResult,
)
def fcpxml_reformat(
    path: str,
    target_width: int = 1080,
    target_height: int = 1920,
    target_format_name: str = "FFVideoFormat1080x1920p2997",
    output_path: str = "",
) -> ToolOutcome[FCPXMLMutationResult]:
    """Reformat a timeline for a different aspect ratio (e.g., 16:9 → 9:16 for vertical).

    Args:
        path: Path to .fcpxml file
        target_width: Target width
        target_height: Target height
        target_format_name: Target format name
        output_path: Output file path
    """

    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))

    source_version = mod.root.get("version", "")

    # Update the format of the primary sequence. When that format resource is
    # shared with assets (or other elements), clone it first so the source
    # media keeps its real frame size instead of being re-described as the
    # target aspect ratio.
    sequence_element = next(mod.root.iter("sequence"), None)
    sequence_format_id = (
        sequence_element.get("format", "") if sequence_element is not None else ""
    )
    format_element = None
    if sequence_format_id:
        format_element = next(
            (
                el
                for el in mod.root.iter("format")
                if el.get("id") == sequence_format_id
            ),
            None,
        )
    if format_element is None:
        format_element = next(mod.root.iter("format"), None)
    if format_element is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "FCPXML format resource not found",
        )
    format_id = format_element.get("id", "")
    shared = format_id and any(
        el is not sequence_element and el.get("format") == format_id
        for el in mod.root.iter()
    )
    if shared and sequence_element is not None:
        used_ids = {el.get("id") for el in mod.root.iter() if el.get("id")}
        numbers = [
            int(value[1:])
            for value in used_ids
            if value.startswith("r") and value[1:].isdigit()
        ]
        new_id = f"r{max(numbers, default=0) + 1}"
        while new_id in used_ids:
            new_id = f"r{int(new_id[1:]) + 1}"
        clone = ET.Element("format", dict(format_element.attrib))
        clone.set("id", new_id)
        resources = mod.root.find("resources")
        if resources is None:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                "FCPXML resources element not found",
            )
        resources.insert(list(resources).index(format_element) + 1, clone)
        sequence_element.set("format", new_id)
        format_element = clone
    format_element.set("width", str(target_width))
    format_element.set("height", str(target_height))
    format_element.set("name", target_format_name)

    target_version = ""
    committed_width = 0
    committed_height = 0
    committed_name = ""

    def validate_reformat(candidate: Path) -> None:
        nonlocal target_version
        nonlocal committed_width
        nonlocal committed_height
        nonlocal committed_name
        root = ET.parse(candidate).getroot()
        candidate_sequence = next(root.iter("sequence"), None)
        candidate_format_id = (
            candidate_sequence.get("format", "")
            if candidate_sequence is not None
            else ""
        )
        candidate_format = next(
            (
                el
                for el in root.iter("format")
                if candidate_format_id and el.get("id") == candidate_format_id
            ),
            None,
        )
        if candidate_format is None:
            candidate_format = next(root.iter("format"), None)
        if candidate_format is None:
            _raise_validation_failure(
                "Reformat candidate is missing its format resource"
            )
        try:
            candidate_width = int(candidate_format.get("width", "0"))
            candidate_height = int(candidate_format.get("height", "0"))
        except ValueError as error:
            raise FCPMCPError(
                ErrorCode.VALIDATION_FAILED,
                "Reformat candidate dimensions are not integers",
            ) from error
        candidate_name = candidate_format.get("name", "")
        if (
            candidate_width != target_width
            or candidate_height != target_height
            or candidate_name != target_format_name
        ):
            _raise_validation_failure(
                "Reformat candidate does not match the requested format"
            )
        target_version = root.get("version", "")
        committed_width = candidate_width
        committed_height = candidate_height
        committed_name = candidate_name

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_reformat,
    )
    return ToolOutcome(
        text=(
            f"Reformatted to {committed_width}x{committed_height}. "
            f"Saved to: {receipt.destination}"
        ),
        structured=FCPXMLMutationResult(
            source_version=source_version,
            target_version=target_version,
            target_width=committed_width,
            target_height=committed_height,
            target_format_name=committed_name,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


# ============================================================================
# Category 8: Batch Operations (6 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=CleanupMutationResult,
)
def fcpxml_fix_flash_frames(
    path: str,
    min_frames: int = 3,
    frame_duration: str = "1001/30000s",
    output_path: str = "",
) -> ToolOutcome[CleanupMutationResult]:
    """Auto-fix flash frames by extending very short clips to minimum duration.

    Args:
        path: Path to .fcpxml file
        min_frames: Minimum frame count (clips shorter than this get extended)
        frame_duration: Frame duration for calculating frame count
        output_path: Output file path
    """
    _parse_time(frame_duration, "frame_duration")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    count = mod.fix_flash_frames(min_frames, frame_duration)
    minimum = RationalTime.from_fcpxml(frame_duration) * min_frames

    def validate_flash_fix(candidate: Path) -> None:
        root = ET.parse(candidate).getroot()
        remaining = [
            element
            for spine in root.iter("spine")
            for element in spine
            if element.tag not in {"gap", "transition"}
            and not RationalTime.from_fcpxml(
                element.get("duration", "0s")
            ).is_zero
            and RationalTime.from_fcpxml(
                element.get("duration", "0s")
            ) < minimum
        ]
        if remaining:
            _raise_validation_failure(
                "Flash-frame candidate still contains short clips"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_flash_fix,
    )
    return ToolOutcome(
        text=(
            f"{count} flash frames fixed. Saved to: "
            f"{receipt.destination}"
        ),
        structured=CleanupMutationResult(
            action="fix_flash_frames",
            changed_count=count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=CleanupMutationResult,
)
def fcpxml_fill_gaps(
    path: str,
    fill_asset_ref: str,
    fill_name: str = "Fill",
    output_path: str = "",
) -> ToolOutcome[CleanupMutationResult]:
    """Replace all gaps in the timeline with clips from a specified asset.

    Args:
        path: Path to .fcpxml file
        fill_asset_ref: Asset resource ID to use as fill (e.g., "r3")
        fill_name: Name for the fill clips
        output_path: Output file path
    """
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    if not any(
        element.get("id") == fill_asset_ref
        for element in mod.root.findall("./resources/asset")
    ):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Asset resource '{fill_asset_ref}' not found",
        )
    prior_gap_count = sum(
        len(spine.findall("gap"))
        for spine in mod.root.iter("spine")
    )
    count = mod.fill_gaps(fill_asset_ref, fill_name)

    def validate_gap_fill(candidate: Path) -> None:
        root = ET.parse(candidate).getroot()
        candidate_gap_count = sum(
            len(spine.findall("gap"))
            for spine in root.iter("spine")
        )
        if prior_gap_count - candidate_gap_count != count:
            _raise_validation_failure(
                "Gap-fill count does not match its candidate output"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_gap_fill,
    )
    return ToolOutcome(
        text=f"{count} gaps filled. Saved to: {receipt.destination}",
        structured=CleanupMutationResult(
            action="fill_gaps",
            changed_count=count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=CleanupMutationResult,
)
def fcpxml_remove_silence(
    path: str,
    silence_threshold_seconds: float = 2.0,
    output_path: str = "",
) -> ToolOutcome[CleanupMutationResult]:
    """Remove gaps longer than the threshold from the timeline.

    Args:
        path: Path to .fcpxml file
        silence_threshold_seconds: Minimum gap duration to remove (seconds)
        output_path: Output file path
    """
    if silence_threshold_seconds < 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "silence_threshold_seconds must be nonnegative",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    prior_gap_count = sum(
        len(spine.findall("gap"))
        for spine in mod.root.iter("spine")
    )
    count = 0
    for spine_el in mod.root.iter("spine"):
        for gap_el in list(spine_el.findall("gap")):
            dur = RationalTime.from_fcpxml(gap_el.get("duration", "0s"))
            if dur.to_seconds() >= silence_threshold_seconds:
                spine_el.remove(gap_el)
                count += 1
        if count > 0:
            mod._recalculate_offsets(spine_el)

    def validate_silence_removal(candidate: Path) -> None:
        root = ET.parse(candidate).getroot()
        candidate_gap_count = sum(
            len(spine.findall("gap"))
            for spine in root.iter("spine")
        )
        if prior_gap_count - candidate_gap_count != count:
            _raise_validation_failure(
                "Silence-removal count does not match its candidate output"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_silence_removal,
    )
    return ToolOutcome(
        text=f"{count} gaps removed. Saved to: {receipt.destination}",
        structured=CleanupMutationResult(
            action="remove_silence",
            changed_count=count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ClipBatchMutationResult,
)
def fcpxml_batch_rename_clips(
    path: str, pattern: str, replacement: str, output_path: str = "",
) -> ToolOutcome[ClipBatchMutationResult]:
    """Rename clips matching a pattern (substring replacement).

    Args:
        path: Path to .fcpxml file
        pattern: Text to find in clip names
        replacement: Text to replace with
        output_path: Output file path
    """
    if not pattern:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "pattern must not be empty",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    prior_names = [
        element.get("name")
        for element in mod.root.iter()
    ]
    count = mod.batch_rename_clips(pattern, replacement)
    if count == 0:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"No clip name contains pattern '{pattern}'",
        )
    expected_names = [
        element.get("name")
        for element in mod.root.iter()
    ]

    def validate_batch_rename(candidate: Path) -> None:
        candidate_names = [
            element.get("name")
            for element in ET.parse(candidate).getroot().iter()
        ]
        if candidate_names != expected_names:
            _raise_validation_failure(
                "Rename candidate does not match the requested names"
            )
        verified_count = sum(
            before != after
            for before, after in zip(
                prior_names,
                candidate_names,
                strict=True,
            )
        )
        if verified_count != count:
            _raise_validation_failure(
                "Rename count does not match its candidate output"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_batch_rename,
    )
    return ToolOutcome(
        text=f"{count} clips renamed. Saved to: {receipt.destination}",
        structured=ClipBatchMutationResult(
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
            operation="rename",
            changed_count=count,
            pattern=pattern,
            replacement=replacement,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=RoleBatchMutationResult,
)
def fcpxml_batch_assign_roles(
    path: str, rules_json: str, output_path: str = "",
) -> ToolOutcome[RoleBatchMutationResult]:
    """Assign roles to clips based on name matching rules.

    Args:
        path: Path to .fcpxml file
        rules_json: JSON array of rules: [{"match": "interview", "role": "Dialogue"}, ...]
        output_path: Output file path
    """
    rules = _load_json_list(rules_json, "rules_json")
    if not rules or not all(
        isinstance(rule, dict)
        and isinstance(rule.get("match"), str)
        and isinstance(rule.get("role"), str)
        for rule in rules
    ):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "rules_json entries must contain string match and role fields",
        )
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    count = mod.batch_assign_roles(rules)
    if count == 0:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "No clips matched the supplied role rules",
        )
    role_tags = {
        "asset-clip",
        "title",
        "audio",
        "video",
    }
    expected_roles = [
        (element.tag, element.get("name"), assigned_role(element))
        for element in mod.root.iter()
        if element.tag in role_tags
    ]

    def validate_role_assignment(candidate: Path) -> None:
        candidate_elements = [
            element
            for element in ET.parse(candidate).getroot().iter()
            if element.tag in role_tags
        ]
        candidate_roles = [
            (element.tag, element.get("name"), assigned_role(element))
            for element in candidate_elements
        ]
        if candidate_roles != expected_roles:
            _raise_validation_failure(
                "Role-assignment candidate does not match requested roles"
            )
        candidate_matches = 0
        for element in candidate_elements:
            if element.tag not in {
            "asset-clip",
            "title",
            "audio",
            "video",
            }:
                continue
            element_name = element.get("name", "")
            matching_rule = next(
                (
                    rule
                    for rule in rules
                    if rule["match"].lower() in element_name.lower()
                ),
                None,
            )
            if matching_rule is not None:
                if assigned_role(element) != matching_rule["role"]:
                    _raise_validation_failure(
                        "Role-assignment candidate contains a wrong role"
                    )
                candidate_matches += 1
        if candidate_matches != count:
            _raise_validation_failure(
                "Role-assignment count does not match candidate output"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_role_assignment,
    )
    return ToolOutcome(
        text=f"{count} roles assigned. Saved to: {receipt.destination}",
        structured=RoleBatchMutationResult(
            rules=[
                RoleRuleRecord(
                    match=rule["match"],
                    role=rule["role"],
                )
                for rule in rules
            ],
            changed_count=count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TransitionBatchMutationResult,
)
def fcpxml_batch_apply_transition(
    path: str,
    duration: str = "30030/30000s",
    name: str = "Cross Dissolve",
    output_path: str = "",
) -> ToolOutcome[TransitionBatchMutationResult]:
    """Add transitions between all adjacent clips in the timeline.

    Args:
        path: Path to .fcpxml file
        duration: Transition duration
        name: Transition name
        output_path: Output file path
    """
    _parse_time(duration, "duration")
    mod = FCPXMLModifier(_resolve_input(path, suffixes={".fcpxml"}))
    prior_matching = sum(
        element.get("name") == name
        and element.get("duration") == duration
        for element in mod.root.iter("transition")
    )
    count = mod.batch_apply_transition(duration, name)
    if count == 0:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "No adjacent clips were available for transitions",
        )
    expected_transitions = [
        (
            element.get("name"),
            element.get("duration"),
            element.get("offset"),
            element.get("ref"),
        )
        for element in mod.root.iter("transition")
    ]

    def validate_transition_batch(candidate: Path) -> None:
        root = ET.parse(candidate).getroot()
        candidate_transitions = [
            (
                element.get("name"),
                element.get("duration"),
                element.get("offset"),
                element.get("ref"),
            )
            for element in root.iter("transition")
        ]
        if candidate_transitions != expected_transitions:
            _raise_validation_failure(
                "Transition candidate does not match requested transitions"
            )
        candidate_matching = sum(
            element.get("name") == name
            and element.get("duration") == duration
            for element in root.iter("transition")
        )
        if candidate_matching - prior_matching != count:
            _raise_validation_failure(
                "Transition count does not match its candidate output"
            )

    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=validate_transition_batch,
    )
    return ToolOutcome(
        text=(
            f"{count} transitions added. Saved to: "
            f"{receipt.destination}"
        ),
        structured=TransitionBatchMutationResult(
            name=name,
            duration=duration,
            changed_count=count,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


# ============================================================================
# Category 9: QC & Validation (6 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=QCReportResult,
)
def fcpxml_qc_report(path: str) -> ToolOutcome[QCReportResult]:
    """Generate a comprehensive quality check report for the timeline.

    Checks: validation, gaps, flash frames, duplicates, pacing.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)

    lines = ["# QC Report\n"]

    # Validation
    validation = _validator.validate_document(doc)
    lines.append("## Validation")
    lines.append(validation.summary())
    lines.append("")

    # Stats
    stats_list = analyze_timeline_stats(doc)
    for stats in stats_list:
        lines.append(f"## Stats: {stats.project_name}")
        lines.append(f"Duration: {stats.total_duration_timecode} ({stats.total_duration_seconds:.1f}s)")
        lines.append(f"Clips: {stats.non_gap_clip_count} (+{stats.gap_count} gaps)")
        lines.append(f"Resolution: {stats.resolution} @ {stats.fps:.2f}fps")
        lines.append(f"Avg clip: {stats.average_clip_duration_seconds:.2f}s")
        lines.append(f"Markers: {stats.marker_count}, Keywords: {stats.keyword_count}")
        lines.append(f"Roles: {', '.join(stats.roles_used)}")
        lines.append("")

    # Gaps
    gaps = detect_gaps(doc)
    if gaps:
        lines.append(f"## Gaps ({len(gaps)})")
        for g in gaps:
            lines.append(f"- {g.offset_timecode}: {g.duration_seconds:.3f}s (between '{g.before_clip}' and '{g.after_clip}')")
        lines.append("")

    # Flash frames
    flashes = detect_flash_frames(doc)
    if flashes:
        lines.append(f"## Flash Frames ({len(flashes)})")
        for f in flashes:
            lines.append(f"- '{f.clip_name}' at {f.offset_timecode}: {f.frame_count} frames ({f.duration_seconds:.3f}s)")
        lines.append("")

    # Duplicates
    dupes = detect_duplicates(doc)
    if dupes:
        lines.append(f"## Duplicate Sources ({len(dupes)})")
        for d in dupes:
            lines.append(f"- '{d.asset_name}' used {len(d.occurrences)}x")
        lines.append("")

    # Pacing
    pacing_list = analyze_pacing(doc)
    for pacing in pacing_list:
        lines.append("## Pacing")
        lines.append(f"Avg shot: {pacing.average_shot_length:.2f}s, Median: {pacing.median_shot_length:.2f}s")
        lines.append(f"Shortest: {pacing.shortest_shot:.3f}s, Longest: {pacing.longest_shot:.2f}s")
        lines.append(f"Distribution: {json.dumps(pacing.histogram)}")

    markdown = "\n".join(lines)
    validation_record = FCPXMLValidationResult(
        valid=validation.valid,
        issues=[_serializable(issue) for issue in validation.issues],
        error_count=len(validation.errors),
        warning_count=len(validation.warnings),
        info_count=(
            len(validation.issues)
            - len(validation.errors)
            - len(validation.warnings)
        ),
        summary=validation.summary(),
    )
    pacing_records = [
        PacingRecord(
            average_shot_length=pacing.average_shot_length,
            median_shot_length=pacing.median_shot_length,
            std_deviation=pacing.std_deviation,
            shortest_shot=pacing.shortest_shot,
            longest_shot=pacing.longest_shot,
            pacing_curve=pacing.pacing_curve,
            histogram=PacingHistogram(
                under_one_second=pacing.histogram.get("< 1s", 0),
                one_to_three_seconds=pacing.histogram.get("1-3s", 0),
                three_to_five_seconds=pacing.histogram.get("3-5s", 0),
                five_to_ten_seconds=pacing.histogram.get("5-10s", 0),
                ten_to_thirty_seconds=pacing.histogram.get("10-30s", 0),
                thirty_seconds_or_more=pacing.histogram.get("30s+", 0),
            ),
        )
        for pacing in pacing_list
    ]
    return ToolOutcome(
        text=markdown,
        structured=QCReportResult(
            validation=validation_record,
            stats=[_serializable(stats) for stats in stats_list],
            gaps=[_serializable(gap) for gap in gaps],
            flash_frames=[_serializable(flash) for flash in flashes],
            duplicates=[_serializable(dupe) for dupe in dupes],
            pacing=pacing_records,
            markdown=markdown,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=MediaLinkCheckResult,
)
def fcpxml_check_media_links(path: str) -> ToolOutcome[MediaLinkCheckResult]:
    """Verify all referenced media files exist on disk.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    for asset in doc.assets.values():
        if asset.src.startswith("file://"):
            PATHS.resolve_reference(url_unquote(asset.src[7:]))
    result = _validator.check_media_links(doc)
    text = "All media files found." if not result.issues else result.summary()
    return ToolOutcome(
        text=text,
        structured=MediaLinkCheckResult(
            issues=[_serializable(issue) for issue in result.issues],
            missing_count=sum(
                issue.message.startswith("Media file not found:")
                for issue in result.issues
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=FrameRateCheckResult,
)
def fcpxml_check_frame_rates(path: str) -> ToolOutcome[FrameRateCheckResult]:
    """Detect mixed frame rate issues in the timeline.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    frame_rates = set()
    formats = []
    for format_id, fmt in doc.formats.items():
        formats.append(
            FrameRateFormatRecord(
                format_id=format_id,
                name=fmt.name,
                frame_duration=fmt.frame_duration.to_fcpxml(),
                fps=fmt.fps,
            )
        )
        if fmt.frame_duration.numerator > 0:
            frame_rates.add(fmt.fps)

    if len(frame_rates) <= 1:
        text = (
            "Consistent frame rate: "
            f"{frame_rates.pop() if frame_rates else 'unknown'}fps"
        )
        mismatches = []
    else:
        text = (
            "MIXED FRAME RATES DETECTED: "
            + ", ".join(f"{rate:.2f}fps" for rate in sorted(frame_rates))
        )
        referenced_fps = next(
            (
                fmt.fps
                for project in doc.all_projects
                if project.sequence
                and (
                    fmt := doc.formats.get(project.sequence.format_ref)
                ) is not None
                and fmt.frame_duration.numerator > 0
            ),
            None,
        )
        expected_fps = (
            referenced_fps
            if referenced_fps is not None
            else next(
                item.fps for item in formats if item.fps in frame_rates
            )
        )
        mismatches = [
            FrameRateMismatchRecord(
                format_id=item.format_id,
                expected_fps=expected_fps,
                actual_fps=item.fps,
            )
            for item in formats
            if item.fps != expected_fps
        ]

    return ToolOutcome(
        text=text,
        structured=FrameRateCheckResult(
            formats=formats,
            mismatches=mismatches,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=AudioLevelCheckResult,
)
def fcpxml_check_audio_levels(path: str) -> ToolOutcome[AudioLevelCheckResult]:
    """Flag clips with potential audio issues (volume adjustments, missing audio).

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    issues = []
    observations = []

    for clip in doc.all_clips:
        if clip.is_gap:
            continue

        # Check if asset has audio
        if clip.ref and clip.ref in doc.assets:
            asset = doc.assets[clip.ref]
            if not asset.has_audio and clip.role in ("Dialogue", "Music", ""):
                message = (
                    f"'{clip.name}': no audio in source "
                    f"(role: {clip.role or 'none'})"
                )
                issues.append(message)
                observations.append(
                    AudioLevelObservationRecord(
                        clip_name=clip.name,
                        kind="missing_audio",
                        message=message,
                        role=clip.role,
                    )
                )

        # Check volume adjustments
        if clip.volume:
            amt = clip.volume.amount
            if "dB" in amt:
                try:
                    db_val = float(amt.replace("dB", ""))
                    if db_val > 6:
                        message = (
                            f"'{clip.name}': very high volume (+{db_val}dB)"
                        )
                        issues.append(message)
                        observations.append(
                            AudioLevelObservationRecord(
                                clip_name=clip.name,
                                kind="high_volume",
                                message=message,
                                role=clip.role,
                                amount_db=db_val,
                            )
                        )
                    elif db_val < -20:
                        message = (
                            f"'{clip.name}': very low volume ({db_val}dB)"
                        )
                        issues.append(message)
                        observations.append(
                            AudioLevelObservationRecord(
                                clip_name=clip.name,
                                kind="low_volume",
                                message=message,
                                role=clip.role,
                                amount_db=db_val,
                            )
                        )
                except ValueError:
                    pass

    text = (
        "No audio issues detected."
        if not issues
        else "Audio issues:\n" + "\n".join(f"- {issue}" for issue in issues)
    )
    return ToolOutcome(
        text=text,
        structured=AudioLevelCheckResult(
            observations=observations,
            limitations=[
                (
                    "Only FCPXML source and volume metadata were inspected; "
                    "no media audio signal or loudness analysis was run."
                )
            ],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=SafeZoneCheckResult,
)
def fcpxml_check_safe_zones(path: str) -> ToolOutcome[SafeZoneCheckResult]:
    """Check for clips with transforms that might push content outside safe zones.

    Args:
        path: Path to .fcpxml file
    """
    doc = _parse_doc(path)
    issues = []
    observations = []

    for clip in doc.all_clips:
        if clip.transform:
            t = clip.transform
            if abs(t.position_x) > 800 or abs(t.position_y) > 450:
                message = (
                    f"'{clip.name}': position ({t.position_x}, {t.position_y}) "
                    "may be outside safe zone"
                )
                issues.append(message)
                observations.append(
                    SafeZoneObservationRecord(
                        clip_name=clip.name,
                        kind="position",
                        message=message,
                        position_x=t.position_x,
                        position_y=t.position_y,
                    )
                )
            if t.scale > 2.0 or t.scale < 0.3:
                message = (
                    f"'{clip.name}': scale {t.scale}x may cause quality issues"
                )
                issues.append(message)
                observations.append(
                    SafeZoneObservationRecord(
                        clip_name=clip.name,
                        kind="scale",
                        message=message,
                        scale=t.scale,
                    )
                )

    text = (
        "All clips within safe zones."
        if not issues
        else "Safe zone concerns:\n"
        + "\n".join(f"- {issue}" for issue in issues)
    )
    return ToolOutcome(
        text=text,
        structured=SafeZoneCheckResult(
            observations=observations,
            limitations=[
                (
                    "Only FCPXML transform metadata was inspected; no rendered "
                    "frames or media pixels were analyzed."
                )
            ],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=DurationCheckResult,
)
def fcpxml_check_duration(
    path: str,
    target_seconds: float,
) -> ToolOutcome[DurationCheckResult]:
    """Verify the timeline fits a target duration.

    Args:
        path: Path to .fcpxml file
        target_seconds: Target duration in seconds
    """
    if target_seconds < 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "target_seconds must be nonnegative",
        )
    doc = _parse_doc(path)
    for project in doc.all_projects:
        if not project.sequence:
            continue
        actual = project.sequence.duration.to_seconds()
        if actual == 0 and project.sequence.spine:
            actual = project.sequence.spine.duration.to_seconds()

        diff = actual - target_seconds
        status = "ON TARGET" if abs(diff) < 1 else ("OVER" if diff > 0 else "UNDER")
        text = (
            f"Project '{project.name}': {actual:.1f}s / "
            f"{target_seconds:.1f}s target "
            f"({status}, diff: {diff:+.1f}s)"
        )
        return ToolOutcome(
            text=text,
            structured=DurationCheckResult(
                project_name=project.name,
                target_seconds=target_seconds,
                actual_seconds=actual,
                delta_seconds=diff,
                tolerance_seconds=1.0,
                within_tolerance=abs(diff) < 1,
            ),
        )

    raise FCPMCPError(
        ErrorCode.TARGET_NOT_FOUND,
        "No project with a sequence was found",
    )


# ============================================================================
# Category 10: Templates & Presets (6 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=MotionTemplateListResult,
)
def fcp_list_motion_templates() -> ToolOutcome[MotionTemplateListResult]:
    """List installed Motion templates (titles, effects, transitions, generators).

    Scans the user Motion Templates folder and the built-in template roots
    inside the installed Final Cut Pro bundle (found by bundle id, so any
    edition name works). Each record carries the FCPXML uid to use for an
    <effect> resource: built-ins use ".../<path below the built-in root>",
    user templates use "~/<path below Motion Templates.localized>". The text
    channel maps each category to its template names.
    """
    from .motion import library

    roots = library.template_roots()
    if not any(root.path.is_dir() for root in roots):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            "No Motion template folders found: "
            + ", ".join(str(root.path) for root in roots),
        )
    templates = library.list_templates(roots)
    categories: dict[str, list[str]] = {}
    for template in templates:
        categories.setdefault(template.category, []).append(template.name)
    return ToolOutcome(
        text=json.dumps(categories, indent=2),
        structured=MotionTemplateListResult(
            templates=[_motion_template_record(template) for template in templates]
        ),
    )


def _motion_template_record(template: Any) -> MotionTemplateRecord:
    return MotionTemplateRecord(
        category=template.category,
        name=template.name,
        path=str(template.path),
        extension=template.extension,
        uid=template.uid,
        source=template.source,
        root=template.root,
        group=list(template.group),
        collection=template.collection,
        large_preview=str(template.large_preview) if template.large_preview else None,
        small_preview=str(template.small_preview) if template.small_preview else None,
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=MotionTemplateSearchResult,
)
def fcp_search_motion_templates(
    query: str = "",
    category: str = "",
    source: str = "",
    limit: int = 50,
) -> ToolOutcome[MotionTemplateSearchResult]:
    """Search installed Motion templates by name, folder, category, or source.

    Same records as fcp_list_motion_templates (including the FCPXML uid),
    filtered and capped so results stay small.

    Args:
        query: Case-insensitive text matched against the name, folders, and uid (all words must match)
        category: Titles, Effects, Transitions, or Generators (empty = all)
        source: "user", "built-in", or empty for both
        limit: Maximum records to return (the total match count is always reported)
    """
    from .motion import library

    if category and category not in library.CATEGORY_EXTENSIONS:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "category must be one of: " + ", ".join(library.CATEGORY_EXTENSIONS),
        )
    if source not in {"", "user", "built-in"}:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            'source must be "user", "built-in", or empty',
        )
    if isinstance(limit, bool) or limit < 1:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "limit must be a positive integer")
    words = query.lower().split()
    matches = [
        template
        for template in library.list_templates()
        if (not category or template.category == category)
        and (not source or template.source == source)
        and all(
            word in " ".join([template.name, *template.group, template.uid]).lower()
            for word in words
        )
    ]
    shown = matches[:limit]
    return ToolOutcome(
        text="\n".join(
            [f"{len(matches)} templates match; showing {len(shown)}."]
            + [f"{t.category}: {t.name} — {t.uid}" for t in shown]
        ),
        structured=MotionTemplateSearchResult(
            total=len(matches),
            truncated=len(matches) > len(shown),
            templates=[_motion_template_record(template) for template in shown],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=MotionTemplateInspectionResult,
)
def fcp_inspect_motion_template(
    template: str,
    max_parameters: int = 200,
) -> ToolOutcome[MotionTemplateInspectionResult]:
    """Read a Motion template's published parameters (never modifies it).

    Each parameter carries the FCPXML <param key>:
    "9999/<object id path>/<channel ids>", where 9999 is the template
    document and the ids come from the template's layers/objects and
    published channel. key_confidence is "confirmed_pattern" when the path
    uses only layers, scene nodes and text styles (the form Final Cut stored
    for Basic Title) and "unverified" when it runs through a filter (e.g. a
    wrapped FxPlug), behavior, or the document root; check those in Final
    Cut before relying on them. Pass keys to params_json of
    fcpxml_add_video_effect, fcpxml_add_connected_title,
    fcpxml_add_connected_generator, or fcpxml_add_transition_template as
    {"<key>": {"name": "<name>", "value": "<value>"}}. Also returns text
    layers (titles), embedded FxPlug plug-ins (name and UUID), and scene
    size/duration.

    Args:
        template: Template uid (".../..." or "~/...") or file path inside a Motion template folder
        max_parameters: Maximum parameters to return (the total is always reported)
    """
    from .motion import library, ozml

    if isinstance(max_parameters, bool) or max_parameters < 1:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "max_parameters must be a positive integer",
        )
    roots = library.template_roots()
    resolved = library.resolve_template(template, roots)
    if resolved is None:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Motion template not found inside a template folder: {template}",
        )
    root, path = resolved
    scanned_root = library.TemplateRoot(
        source=root.source, path=root.path.resolve(), label=root.label
    )
    record = next(
        (
            candidate
            for candidate in library.scan_root(scanned_root)
            if candidate.path == path
        ),
        None,
    )
    if record is None:
        raise FCPMCPError(
            ErrorCode.UNSUPPORTED_CONTRACT,
            f"File is not a template of its category folder: {path}",
        )
    try:
        inspection = ozml.inspect_template(path, max_parameters=max_parameters)
    except ozml.TemplateParseError as error:
        raise FCPMCPError(ErrorCode.VALIDATION_FAILED, str(error)) from error
    structured = MotionTemplateInspectionResult(
        template=_motion_template_record(record),
        ozml_version=inspection.ozml_version,
        width=inspection.width,
        height=inspection.height,
        duration_frames=inspection.duration_frames,
        frame_rate=inspection.frame_rate,
        theme=inspection.theme,
        parameters=[
            MotionTemplateParameterRecord(
                name=item.name,
                key=item.key,
                published_name=item.published_name,
                object_id=item.object_id,
                object_name=item.object_name,
                channel=item.channel,
                kind=item.kind,
                default=item.default,
                value=item.value,
                minimum=item.minimum,
                maximum=item.maximum,
                options=list(item.options),
                key_basis=item.key_basis,
                key_confidence=item.key_confidence,
            )
            for item in inspection.parameters
        ],
        total_parameters=inspection.total_parameters,
        unnamed_parameters=inspection.unnamed_parameters,
        truncated=inspection.truncated,
        text_layers=[
            MotionTemplateTextLayerRecord(
                name=layer.name,
                object_id=layer.object_id,
                object_key=layer.object_key,
                text=layer.text,
            )
            for layer in inspection.text_layers
        ],
        plugins=[
            MotionTemplatePluginRecord(
                object_name=plugin.object_name,
                plugin_name=plugin.plugin_name,
                plugin_uuid=plugin.plugin_uuid,
                plugin_version=plugin.plugin_version,
            )
            for plugin in inspection.plugins
        ],
    )
    shown = len(structured.parameters)
    return ToolOutcome(
        text=(
            f"{record.category.removesuffix('s')} "
            f"'{record.name}' ({record.uid}): {shown} of "
            f"{inspection.total_parameters} parameters, "
            f"{len(structured.text_layers)} text layers, "
            f"{len(structured.plugins)} plug-ins"
        ),
        structured=structured,
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=ShareDestinationListResult,
)
def fcp_list_share_destinations() -> ToolOutcome[ShareDestinationListResult]:
    """List configured FCP share destinations."""
    from .utils.paths import fcp_destinations_dir

    dest_dir = fcp_destinations_dir()
    if not dest_dir.exists():
        return ToolOutcome(
            text=json.dumps({"destinations": []}, indent=2),
            structured=ShareDestinationListResult(destinations=[]),
        )

    destinations = []
    for f in dest_dir.glob("*.fcpdestination"):
        destinations.append(f.stem)

    return ToolOutcome(
        text=json.dumps({"destinations": destinations}, indent=2),
        structured=ShareDestinationListResult(destinations=destinations),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=InstalledEffectListResult,
)
def fcp_discover_effects() -> ToolOutcome[InstalledEffectListResult]:
    """List available FCP effects and transitions by scanning known locations."""
    # Check Motion templates for effects
    from .utils.paths import motion_templates_dir

    templates_dir = motion_templates_dir()
    result = {"built_in_transitions": [], "built_in_titles": [], "custom_effects": []}

    # Built-in transitions are well-known
    result["built_in_transitions"] = [
        "Cross Dissolve", "Fade to Color", "Fade to Black",
        "Wipe", "Band Wipe", "Center Wipe", "Checker Wipe", "Clock Wipe",
        "Edge Wipe", "Gradient Wipe", "Inset Wipe", "Jaws Wipe",
        "Barn Door", "Cube", "Doorway", "Mosaic", "Page Curl", "Puzzle", "Ripple",
        "Spin", "Swap", "Swing", "Zoom & Pan",
    ]

    result["built_in_titles"] = [
        "Basic Title", "Basic Lower Third", "Custom Lower Third",
        "Bumper/Opener", "Centered Title", "Credits", "Focus",
        "Gradient", "Line Title", "Scrolling Credits",
    ]

    if templates_dir.exists():
        for effect_dir in (templates_dir / "Effects.localized").rglob("*.moef") if (templates_dir / "Effects.localized").exists() else []:
            result["custom_effects"].append(effect_dir.stem)

    return ToolOutcome(
        text=json.dumps(result, indent=2),
        structured=InstalledEffectListResult(
            effects=result["custom_effects"],
            transitions=result["built_in_transitions"],
            titles=result["built_in_titles"],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=TemplateListResult,
)
def fcpxml_list_templates(
    templates_dir: str = "",
) -> ToolOutcome[TemplateListResult]:
    """List available FCPXML template files.

    Args:
        templates_dir: Directory to search (default: FCP_PROJECTS_DIR)
    """
    search_dir = (
        _resolve_input(templates_dir, kind="dir")
        if templates_dir
        else CONFIG.output_dir
    )
    templates = []
    for f in search_dir.rglob("*.fcpxml"):
        if "template" in f.stem.lower() or "preset" in f.stem.lower():
            templates.append(str(f))
    return ToolOutcome(
        text=json.dumps({"templates": templates}, indent=2),
        structured=TemplateListResult(
            templates=templates,
            directory=str(search_dir),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=UnsupportedToolResult,
)
def fcpxml_apply_template(
    template_path: str,
    clips_json: str,
    project_name: str = "From Template",
    output_path: str = "",
) -> ToolOutcome[UnsupportedToolResult]:
    """Apply an FCPXML template to a set of clips.

    Clip substitution is intentionally unavailable until a stable schema exists.

    Args:
        template_path: Path to template .fcpxml file
        clips_json: JSON array of clips to insert
        project_name: New project name
        output_path: Where to save
    """
    raise FCPMCPError(
        ErrorCode.UNSUPPORTED_CONTRACT,
        (
            "Template clip replacement has no stable clip substitution "
            "schema in v0.2.1"
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=TemplateSaveResult,
)
def fcpxml_save_template(
    path: str,
    template_name: str,
    output_dir: str = "",
) -> ToolOutcome[TemplateSaveResult]:
    """Save the current FCPXML structure as a reusable template.

    Args:
        path: Path to .fcpxml file to use as template
        template_name: Name for the template
        output_dir: Directory to save template (default: FCP_PROJECTS_DIR)
    """
    src = _resolve_input(path, suffixes={".fcpxml"})
    filename = f"template_{template_name}.fcpxml"
    requested = str(Path(output_dir) / filename) if output_dir else filename
    dest = _resolve_output(
        requested,
        input_path=src,
        suffixes={".fcpxml"},
    )
    source_reference = _artifact_reference_for_path(src)

    def validate_template_copy(candidate: Path) -> None:
        candidate_reference = _artifact_reference_for_path(candidate)
        if candidate_reference.sha256 != source_reference.sha256:
            _raise_validation_failure(
                "Template candidate does not match its source bytes"
            )

    receipt = commit_fcpxml_bytes(
        source=src,
        destination=dest,
        xml_bytes=src.read_bytes(),
        validate_candidate=validate_template_copy,
        event_format=CONFIG.log_format,
        operation="save_template",
    )
    template_reference = _artifact_reference(receipt)
    return ToolOutcome(
        text=f"Template saved: {receipt.destination}",
        structured=TemplateSaveResult(
            template=template_reference,
            source_path=source_reference.path,
            source_sha256=source_reference.sha256,
            backup_path=(
                str(receipt.backup_path.resolve())
                if receipt.backup_path is not None
                else None
            ),
            receipt=_receipt_result(receipt),
        ),
    )


# ============================================================================
# Category 1: Library Inspection — live FCP (6 tools)
# ============================================================================

_UNVERIFIED_FCP_WARNING = (
    "The automation command returned, but Final Cut Pro state was not "
    "independently observed."
)
_UNVERIFIED_COMPRESSOR_WARNING = (
    "Compressor accepted the command, but durable job state was not "
    "independently observed."
)


def _live_json(raw: str, context: str) -> object:
    def reject_nonstandard_constant(value: str) -> None:
        raise ValueError(f"nonstandard JSON constant: {value}")

    try:
        return json.loads(
            raw,
            parse_constant=reject_nonstandard_constant,
        )
    except (json.JSONDecodeError, ValueError) as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"{context} returned malformed JSON",
        ) from error


def _collection_result(
    raw: str,
    *,
    collection_type: str,
    record_model: type[LibraryRecord | EventRecord | ProjectRecord],
    parent_filter: CollectionParentFilter | None,
) -> _TextToolOutcome:
    payload = _live_json(raw, f"FCP {collection_type} query")
    if not isinstance(payload, list):
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"FCP {collection_type} query returned a non-list response",
        )
    expected_keys = {
        "libraries": {"name", "id", "file"},
        "events": {"library", "name", "id"},
        "projects": {
            "library",
            "event",
            "name",
            "id",
            "duration",
        },
    }[collection_type]
    if any(
        not isinstance(item, dict) or set(item) != expected_keys
        for item in payload
    ):
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"FCP {collection_type} query returned an invalid response shape",
        )
    try:
        records = [
            record_model.model_validate(
                {
                    **item,
                    "kind": {
                        "libraries": "library",
                        "events": "event",
                        "projects": "project",
                    }[collection_type],
                }
            )
            for item in payload
        ]
        structured = FCPCollectionResult(
            collection_type=collection_type,
            parent_filter=parent_filter,
            names=[record.name for record in records],
            records=records,
        )
    except (TypeError, ValueError) as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"FCP {collection_type} query returned an invalid response shape",
        ) from error
    return _TextToolOutcome(text=raw, structured=structured)


def _time_observation(
    value: object,
    field: str,
) -> FCPTimeObservation | None:
    if value is None:
        return None
    try:
        return FCPTimeObservation.model_validate(value)
    except ValueError as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"FCP timeline query returned an invalid {field}",
        ) from error


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=FCPRunningResult,
)
def fcp_is_running() -> ToolOutcome[FCPRunningResult]:
    """Check if Final Cut Pro is currently running.

    The installed edition is found by bundle id; the check reads the app's
    running state and does not launch it or need Automation permission.
    """
    app = automation.find_final_cut_pro()
    if app is None:
        return _TextToolOutcome(
            text=json.dumps({"running": False}),
            structured=FCPRunningResult(
                running=False, observation_method="application_running_state"
            ),
        )
    try:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                "return application id (item 1 of argv) is running",
                "-e",
                "end run",
                app.bundle_id,
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError as error:
        raise FCPMCPError(
            ErrorCode.DEPENDENCY_MISSING,
            "osascript executable was not found",
        ) from error
    except PermissionError as error:
        raise FCPMCPError(
            ErrorCode.PERMISSION_DENIED,
            f"Could not execute osascript: {error}",
        ) from error
    except subprocess.TimeoutExpired as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "Final Cut Pro process probe timed out",
        ) from error
    except OSError as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"Final Cut Pro process probe failed: {error}",
        ) from error

    if result.returncode:
        detail = (result.stderr or result.stdout or "no command output").strip()
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"Final Cut Pro process probe exited with status {result.returncode}: {detail}",
        )
    state = result.stdout.strip().lower()
    if state not in {"true", "false"}:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "Final Cut Pro process probe returned an unexpected response",
        )
    text = json.dumps({"running": state == "true"})
    return _TextToolOutcome(
        text=text,
        structured=FCPRunningResult(
            running=state == "true",
            observation_method="application_running_state",
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=FCPCollectionResult,
)
def fcp_get_libraries() -> ToolOutcome[FCPCollectionResult]:
    """Get all open libraries in Final Cut Pro (requires FCP to be running)."""
    raw = automation.run_osascript(
        automation.FCP_LIBRARIES,
        config=CONFIG,
    )
    return _collection_result(
        raw,
        collection_type="libraries",
        record_model=LibraryRecord,
        parent_filter=None,
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=FCPCollectionResult,
)
def fcp_get_events(library_name: str = "") -> ToolOutcome[FCPCollectionResult]:
    """Get events in a library (or all libraries if name not specified).

    Args:
        library_name: Library name to filter (optional)
    """
    raw = automation.run_osascript(
        automation.FCP_EVENTS,
        [library_name],
        config=CONFIG,
    )
    return _collection_result(
        raw,
        collection_type="events",
        record_model=EventRecord,
        parent_filter=(
            CollectionParentFilter(
                field="library_name",
                value=library_name,
            )
            if library_name
            else None
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=FCPCollectionResult,
)
def fcp_get_projects(event_name: str = "") -> ToolOutcome[FCPCollectionResult]:
    """Get projects in an event (or all events if name not specified).

    Args:
        event_name: Event name to filter (optional)
    """
    raw = automation.run_osascript(
        automation.FCP_PROJECTS,
        [event_name],
        config=CONFIG,
    )
    return _collection_result(
        raw,
        collection_type="projects",
        record_model=ProjectRecord,
        parent_filter=(
            CollectionParentFilter(
                field="event_name",
                value=event_name,
            )
            if event_name
            else None
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=FCPTimelineInfoResult,
)
def fcp_get_timeline_info() -> ToolOutcome[FCPTimelineInfoResult]:
    """Get info about the current/first timeline in FCP."""
    raw = automation.run_osascript(
        automation.FCP_TIMELINE_INFO,
        config=CONFIG,
    )
    payload = _live_json(raw, "FCP timeline query")
    if (
        isinstance(payload, dict)
        and set(payload) == {"error"}
        and isinstance(payload["error"], str)
        and payload["error"]
    ):
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Timeline unavailable: {payload['error']}",
        )
    if not isinstance(payload, dict):
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "FCP timeline query returned a non-object response",
        )
    if set(payload) != {
        "library",
        "event",
        "project",
        "duration",
        "frameDuration",
        "tcFormat",
    }:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "FCP timeline query returned an invalid response shape",
        )
    try:
        structured = FCPTimelineInfoResult(
            library=payload["library"],
            event=payload["event"],
            project=payload["project"],
            duration=_time_observation(payload["duration"], "duration"),
            frame_duration=_time_observation(
                payload["frameDuration"],
                "frame duration",
            ),
            timecode_format=payload["tcFormat"],
            playhead=None,
            selection_range=None,
            warnings=[
                (
                    "The current JXA response does not observe the playhead "
                    "position."
                ),
                (
                    "The current JXA response does not observe a timeline "
                    "selection or range."
                ),
            ],
        )
    except ValueError as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "FCP timeline query returned invalid field values",
        ) from error
    return _TextToolOutcome(text=raw, structured=structured)


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=FCPAppStateResult,
)
def fcp_get_app_state() -> ToolOutcome[FCPAppStateResult]:
    """Get FCP application state — version, frontmost status."""
    raw = automation.run_osascript(
        automation.FCP_APP_STATE,
        config=CONFIG,
    )
    payload = _live_json(raw, "FCP application-state query")
    if not isinstance(payload, dict) or set(payload) != {
        "name",
        "version",
        "frontmost",
        "libraryCount",
    }:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "FCP application-state query returned an invalid response shape",
        )
    try:
        structured = FCPAppStateResult(
            name=payload["name"],
            version=payload["version"],
            frontmost=payload["frontmost"],
            library_count=payload["libraryCount"],
        )
    except ValueError as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "FCP application-state query returned invalid field values",
        ) from error
    return _TextToolOutcome(text=raw, structured=structured)


# ============================================================================
# Category 6: FCP Live Control (10 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPOpenLibraryResult,
)
def fcp_open_library(
    library_path: str,
) -> ToolOutcome[FCPOpenLibraryResult]:
    """Open a FCP library file.

    Args:
        library_path: Path to .fcpbundle file
    """
    automation.require_live_control(CONFIG)
    path = _resolve_input(
        library_path,
        kind="dir",
        suffixes={".fcpbundle"},
    )
    try:
        subprocess.run(["open", str(path)], check=True, timeout=10)
        text = f"Opening library: {path}"
        return _TextToolOutcome(
            text=text,
            structured=FCPOpenLibraryResult(
                request=FCPOpenLibraryRequest(library_path=str(path)),
                raw_response=text,
                verification_status=VerificationStatus.UNVERIFIED,
                observed_outcome=None,
                warnings=[_UNVERIFIED_FCP_WARNING],
            ),
        )
    except subprocess.TimeoutExpired as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "Timed out while opening the FCP library",
        ) from error
    except (subprocess.CalledProcessError, OSError) as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"Could not open the FCP library: {error}",
        ) from error


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPImportXMLResult,
)
def fcp_import_xml(fcpxml_path: str) -> ToolOutcome[FCPImportXMLResult]:
    """Import an FCPXML file into Final Cut Pro.

    Final Cut Pro controls destination selection. Select and confirm the
    intended library in its import dialog; this tool does not target a library.

    Args:
        fcpxml_path: Path to .fcpxml file
    """
    automation.require_live_control(CONFIG)
    path = _resolve_input(fcpxml_path, suffixes={".fcpxml"})
    try:
        app = automation.final_cut_app()
        subprocess.run(["open", "-b", app.bundle_id, str(path)], check=True, timeout=10)
        text = f"Importing FCPXML: {path}"
        return _TextToolOutcome(
            text=text,
            structured=FCPImportXMLResult(
                request=FCPImportXMLRequest(fcpxml_path=str(path)),
                raw_response=text,
                verification_status=VerificationStatus.UNVERIFIED,
                observed_outcome=None,
                warnings=[
                    _UNVERIFIED_FCP_WARNING,
                    "Final Cut Pro controls the import destination. Confirm the intended library in its import dialog; this tool does not select or verify it.",
                ],
            ),
        )
    except subprocess.TimeoutExpired as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "Timed out while importing FCPXML",
        ) from error
    except (subprocess.CalledProcessError, OSError) as error:
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            f"Could not import FCPXML: {error}",
        ) from error


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=PreparedImportResult,
    strict_arguments=True,
)
def fcpxml_prepare_import(path: str, library_path: str) -> ToolOutcome[PreparedImportResult]:
    """Prepare and Apple-DTD-validate one event/project for an existing destination library.

    Does not contact Final Cut. Review the returned artifact, target and plan hash
    before approving fcp_request_import. Media must use scoped local file URLs.
    """
    result = ImportBridge(CONFIG).prepare(path, library_path)
    return ToolOutcome(text=f"Prepared import {result.prepared_id}; no app request sent.", structured=result)


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=ImportBridgeResult,
    strict_arguments=True,
)
def fcp_request_import(prepared_id: str, expected_plan_sha256: str) -> ToolOutcome[ImportBridgeResult]:
    """Request one exactly reviewed import using Apple's Open Document AppleEvent.

    Requires live control, client approval mode and the prepared plan hash. The
    destination must be uniquely open and event name unused. Acceptance is not
    completion. Recorded or uncertain dispatches are never automatically resent.
    """
    result = ImportBridge(CONFIG).request(prepared_id, expected_plan_sha256)
    return ToolOutcome(text=f"Import request {prepared_id}: {result.status}.", structured=result)


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=SafetyHints(read_only=False, destructive=False, idempotent=True, open_world=True),
    result_model=ImportBridgeResult,
    strict_arguments=True,
)
def fcp_reconcile_import(prepared_id: str) -> ToolOutcome[ImportBridgeResult]:
    """Inspect FCP library/event/project metadata without importing or modifying the app.

    Updates private pending-request bookkeeping. Matching metadata does not prove
    full timeline contents or rendering; export/render remain app-dependent.
    """
    result = ImportBridge(CONFIG).reconcile(prepared_id)
    return ToolOutcome(text=f"Import reconciliation {prepared_id}: {result.status}.", structured=result)


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPExportXMLResult,
)
def fcp_export_xml() -> ToolOutcome[FCPExportXMLResult]:
    """Trigger XML export in FCP via menu automation (requires Accessibility permissions)."""
    raw = automation.run_osascript(
        automation.FCP_EXPORT_XML,
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPExportXMLResult(
            request=EmptyActionRequest(),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPPlaybackResult,
)
def fcp_playback(action: str = "toggle") -> ToolOutcome[FCPPlaybackResult]:
    """Control FCP playback.

    Args:
        action: "play", "pause", "stop", or "toggle" (space bar)
    """
    key_map = {
        "toggle": "space",
        "play": "l",
        "stop": "k",
        "pause": "k",
    }
    if action not in key_map:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"Unsupported playback action: {action}",
        )
    raw = automation.run_osascript(
        automation.FCP_PLAYBACK,
        [action, key_map[action]],
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPPlaybackResult(
            request=FCPPlaybackRequest(
                playback_action=action,
                key=key_map[action],
            ),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPNavigateResult,
)
def fcp_navigate(timecode: str = "") -> ToolOutcome[FCPNavigateResult]:
    """Navigate to a specific timecode in FCP.

    Args:
        timecode: Timecode to navigate to (e.g., "00:01:30:00"). Opens timecode entry if provided.
    """
    if not timecode:
        raise FCPMCPError(ErrorCode.INVALID_ARGUMENTS, "No timecode provided")

    # Control+P opens the timecode entry field in FCP
    clean_tc = timecode.replace(":", "").replace(";", "")
    raw = automation.run_osascript(
        automation.FCP_NAVIGATE,
        [timecode, clean_tc],
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPNavigateResult(
            request=FCPNavigateRequest(
                timecode=timecode,
                normalized_timecode=clean_tc,
            ),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPSelectToolResult,
)
def fcp_select_tool(tool: str = "select") -> ToolOutcome[FCPSelectToolResult]:
    """Switch FCP editing tool.

    Args:
        tool: "select" (A), "trim" (T), "position" (P), "range" (R), "blade" (B), "zoom" (Z), "hand" (H)
    """
    tool_keys = {
        "select": "a", "trim": "t", "position": "p",
        "range": "r", "blade": "b", "zoom": "z", "hand": "h",
    }
    if tool not in tool_keys:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"Unsupported FCP tool: {tool}",
        )
    raw = automation.run_osascript(
        automation.FCP_SELECT_TOOL,
        [tool, tool_keys[tool]],
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPSelectToolResult(
            request=FCPSelectToolRequest(
                tool=tool,
                key=tool_keys[tool],
            ),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPUndoResult,
)
def fcp_undo() -> ToolOutcome[FCPUndoResult]:
    """Undo the last action in FCP."""
    raw = automation.run_osascript(
        automation.FCP_UNDO,
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPUndoResult(
            request=EmptyActionRequest(),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPRedoResult,
)
def fcp_redo() -> ToolOutcome[FCPRedoResult]:
    """Redo the last undone action in FCP."""
    raw = automation.run_osascript(
        automation.FCP_REDO,
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPRedoResult(
            request=EmptyActionRequest(),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPMenuCommandResult,
)
def fcp_menu_command(menu_path: str) -> ToolOutcome[FCPMenuCommandResult]:
    """Execute any FCP menu command by path.

    Args:
        menu_path: Menu path like "File > Export XML..." or "Edit > Select All"
    """
    parts = [p.strip() for p in menu_path.split(">")]
    if len(parts) not in {2, 3} or any(not part for part in parts):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Menu path must contain two or three nonempty components",
        )
    validated_json = json.dumps(parts, separators=(",", ":"))
    raw = automation.run_osascript(
        automation.FCP_MENU_COMMAND,
        [validated_json, menu_path, *parts],
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPMenuCommandResult(
            request=FCPMenuCommandRequest(
                menu_path=menu_path,
                components=parts,
            ),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPKeyboardShortcutResult,
)
def fcp_keyboard_shortcut(
    keys: str,
) -> ToolOutcome[FCPKeyboardShortcutResult]:
    """Send a keyboard shortcut to FCP.

    Args:
        keys: Shortcut description like "cmd+c", "cmd+shift+e", "option+w"
    """
    key, modifiers = automation.parse_shortcut(keys)
    raw = automation.run_osascript(
        automation.FCP_KEYBOARD_SHORTCUT,
        [keys, key, *modifiers],
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPKeyboardShortcutResult(
            request=FCPKeyboardShortcutRequest(
                keys=keys,
                key=key,
                modifiers=list(modifiers),
            ),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


# ============================================================================
# Category 7: Export & Encoding (6 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=FCPShareResult,
)
def fcp_share(destination: str = "") -> ToolOutcome[FCPShareResult]:
    """Trigger a share/export from FCP.

    Args:
        destination: Share destination name (opens default if empty)
    """
    raw = automation.run_osascript(
        automation.FCP_SHARE,
        [destination],
        timeout=30,
        config=CONFIG,
    )
    return _TextToolOutcome(
        text=raw,
        structured=FCPShareResult(
            request=FCPShareRequest(destination=destination),
            raw_response=raw,
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            warnings=[_UNVERIFIED_FCP_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_WRITE,
    safety_hints=LIVE_WRITE,
    result_model=CompressorSubmissionResult,
)
def compressor_encode(
    input_path: str,
    setting_path: str = "",
    output_dir: str = "",
    batch_name: str = "MCP Encode",
) -> ToolOutcome[CompressorSubmissionResult]:
    """Encode a file using Compressor CLI.

    Args:
        input_path: Path to input media file
        setting_path: Path to Compressor preset (.cmprstng)
        output_dir: Output directory
        batch_name: Batch name for Compressor
    """
    from .media.ffprobe import _run_checked
    from .utils.paths import compressor_binary

    automation.require_live_control(CONFIG)
    comp = compressor_binary()
    if not comp.exists():
        raise FCPMCPError(
            ErrorCode.DEPENDENCY_MISSING,
            f"Compressor not found at {comp}",
        )

    source = _resolve_input(input_path)
    cmd = [str(comp), "-batchName", batch_name, "-jobpath", str(source)]
    setting_value = None
    if setting_path:
        setting = _resolve_input(setting_path, suffixes={".cmprstng"})
        setting_value = str(setting)
        cmd.extend(["-settingpath", str(setting)])
    destination_value = None
    if output_dir:
        destination = _resolve_output(
            output_dir,
            input_path=source,
        )
        if not destination.is_dir():
            raise FCPMCPError(
                ErrorCode.INVALID_PATH,
                f"Compressor output directory not found: {destination}",
            )
        destination_value = str(destination)
        cmd.extend(["-locationpath", str(destination)])

    result = _run_checked(cmd, timeout=30)
    text = f"Compressor encode started: {result.stdout or result.stderr}"
    return _TextToolOutcome(
        text=text,
        structured=CompressorSubmissionResult(
            request=CompressorSubmissionRequest(
                source_path=str(source),
                setting_path=setting_value,
                output_directory=destination_value,
                batch_name=batch_name,
            ),
            command=CompressorCommandResult(
                argv=list(cmd),
                returncode=result.returncode,
                stdout=result.stdout or "",
                stderr=result.stderr or "",
            ),
            verification_status=VerificationStatus.UNVERIFIED,
            observed_outcome=None,
            job_identifier=parse_compressor_job_identifier(
                result.stdout or ""
            ),
            warnings=[_UNVERIFIED_COMPRESSOR_WARNING],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.LIVE_READ,
    safety_hints=LIVE_READ,
    result_model=CompressorSettingsResult,
)
def compressor_list_settings() -> ToolOutcome[CompressorSettingsResult]:
    """List available Compressor encoding presets."""
    from .media.ffprobe import _run_checked
    from .utils.paths import compressor_binary, compressor_settings_dir

    # Built-in settings from Compressor
    settings_dir = compressor_settings_dir()
    custom = []
    resolved_custom = []
    if settings_dir.exists():
        for f in settings_dir.rglob("*.cmprstng"):
            custom.append(str(f))
            resolved_custom.append(str(f.resolve()))

    # Also try listing via Compressor CLI
    comp = compressor_binary()
    built_in = []
    if comp.exists():
        result = _run_checked([str(comp), "-info"], timeout=10)
        built_in = [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip()
        ]

    text = json.dumps(
        {"custom_presets": custom, "cli_info": built_in},
        indent=2,
    )
    warnings = []
    if custom:
        warnings.append(
            "Custom setting paths were discovered, but preset contents were "
            "not validated."
        )
    if built_in:
        warnings.append(
            "Compressor -info output is retained as raw CLI information."
        )
    return _TextToolOutcome(
        text=text,
        structured=CompressorSettingsResult(
            custom_settings=[
                CompressorCustomSettingRecord(path=path)
                for path in resolved_custom
            ],
            cli_information=[
                CompressorCLIInformationRecord(raw_line=line)
                for line in built_in
            ],
            warnings=warnings,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ExportResult,
)
def fcpxml_export_resolve(
    path: str,
    output_path: str = "",
) -> ToolOutcome[ExportResult]:
    """Convert FCPXML to DaVinci Resolve-compatible format (FCPXML v1.9).

    Args:
        path: Path to .fcpxml file
        output_path: Output file path
    """

    source = _resolve_input(path, suffixes={".fcpxml"})
    source_reference = _artifact_reference_for_path(source)
    mod = FCPXMLModifier(source)
    # Downgrade version for Resolve compatibility
    mod.root.set("version", "1.9")

    # Remove FCP-specific attributes that Resolve doesn't understand
    for el in mod.root.iter():
        for attr in list(el.attrib.keys()):
            if attr in ("tcFormat",):
                # Resolve handles this differently but it's fine to keep
                pass

    if not output_path:
        output_path = str(
            mod.path.parent / f"{mod.path.stem}_resolve.fcpxml"
        )
    receipt = _save_modifier_receipt(
        mod,
        output_path,
        validate_candidate=_validate_resolve_export,
    )
    return ToolOutcome(
        text=(
            "Resolve-compatible FCPXML saved: "
            f"{receipt.destination}"
        ),
        structured=ExportResult(
            format="resolve",
            source=source_reference,
            artifact=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ExportResult,
)
def fcpxml_export_fcp7(
    path: str,
    output_path: str = "",
) -> ToolOutcome[ExportResult]:
    """Convert FCPXML to FCP7 XML format (compatible with Premiere Pro and Avid).

    Args:
        path: Path to .fcpxml file
        output_path: Output file path
    """
    import xml.etree.ElementTree as ET

    source = _resolve_input(path, suffixes={".fcpxml"})
    source_reference = _artifact_reference_for_path(source)
    doc = _parser.parse(source)

    # Build FCP7 XMEML
    xmeml = ET.Element("xmeml")
    xmeml.set("version", "5")

    for project in doc.all_projects:
        proj_el = ET.SubElement(xmeml, "project")
        name_el = ET.SubElement(proj_el, "name")
        name_el.text = project.name

        if not project.sequence or not project.sequence.spine:
            continue

        seq = project.sequence
        seq_el = ET.SubElement(proj_el, "sequence")
        seq_name = ET.SubElement(seq_el, "name")
        seq_name.text = project.name

        # Duration
        dur_el = ET.SubElement(seq_el, "duration")
        dur_el.text = str(round(seq.duration.to_seconds() * 30))  # in frames at 30fps

        # Rate
        rate_el = ET.SubElement(seq_el, "rate")
        tb_el = ET.SubElement(rate_el, "timebase")
        fmt = doc.formats.get(seq.format_ref)
        tb_el.text = str(round(fmt.fps)) if fmt else "30"

        # Media
        media_el = ET.SubElement(seq_el, "media")
        video_el = ET.SubElement(media_el, "video")
        track_el = ET.SubElement(video_el, "track")

        for clip in seq.spine.clips:
            if clip.is_gap:
                continue
            clipitem = ET.SubElement(track_el, "clipitem")
            ci_name = ET.SubElement(clipitem, "name")
            ci_name.text = clip.name

            start_el = ET.SubElement(clipitem, "start")
            start_el.text = str(round(clip.offset.to_seconds() * 30))
            end_el = ET.SubElement(clipitem, "end")
            end_el.text = str(round(clip.end_offset.to_seconds() * 30))

            in_el = ET.SubElement(clipitem, "in")
            in_el.text = str(round(clip.start.to_seconds() * 30))
            out_el = ET.SubElement(clipitem, "out")
            out_el.text = str(round(clip.source_end.to_seconds() * 30))

            # File reference
            if clip.ref and clip.ref in doc.assets:
                asset = doc.assets[clip.ref]
                file_el = ET.SubElement(clipitem, "file")
                file_el.set("id", clip.ref)
                fname = ET.SubElement(file_el, "name")
                fname.text = asset.name
                pathurl = ET.SubElement(file_el, "pathurl")
                pathurl.text = asset.src

    destination = _resolve_output(
        output_path or str(source.parent / f"{source.stem}_fcp7.xml"),
        input_path=source,
        suffixes={".xml"},
    )
    ET.indent(xmeml, space="    ")
    xml_text = ET.tostring(
        xmeml,
        encoding="unicode",
        xml_declaration=True,
    )
    write_receipt = atomic_replace_bytes(
        destination,
        f"{xml_text}\n".encode(),
        validate=_validate_fcp7_export,
        event_format=CONFIG.log_format,
    )
    return ToolOutcome(
        text=f"FCP7 XML saved: {write_receipt.destination}",
        structured=ExportResult(
            format="fcp7",
            source=source_reference,
            artifact=_artifact_reference_for_path(
                write_receipt.destination,
                media_type="application/xml",
            ),
            receipt=_atomic_receipt_result(
                write_receipt,
                source=source_reference,
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=ExportResult,
)
def fcpxml_export_edl(
    path: str,
    output_path: str = "",
) -> ToolOutcome[ExportResult]:
    """Export timeline as EDL (Edit Decision List).

    Args:
        path: Path to .fcpxml file
        output_path: Output .edl file path
    """
    source = _resolve_input(path, suffixes={".fcpxml"})
    source_reference = _artifact_reference_for_path(source)
    doc = _parser.parse(source)
    fmt = next(iter(doc.formats.values())) if doc.formats else None
    fps = fmt.fps if fmt else 29.97

    lines = ["TITLE: " + (doc.all_projects[0].name if doc.all_projects else "Untitled")]
    lines.append(f"FCM: {'DROP FRAME' if fps in (29.97, 59.94) else 'NON-DROP FRAME'}")
    lines.append("")

    edit_num = 1
    for project in doc.all_projects:
        if not project.sequence or not project.sequence.spine:
            continue
        for clip in project.sequence.spine.non_gap_clips:
            asset = doc.assets.get(clip.ref)
            reel = asset.name[:8] if asset else "AX"

            src_in = clip.start.to_timecode(fps)
            src_out = clip.source_end.to_timecode(fps)
            rec_in = clip.offset.to_timecode(fps)
            rec_out = clip.end_offset.to_timecode(fps)

            lines.append(f"{edit_num:03d}  {reel:8s} V     C        {src_in} {src_out} {rec_in} {rec_out}")

            if clip.name:
                lines.append(f"* FROM CLIP NAME: {clip.name}")

            lines.append("")
            edit_num += 1

    edl_content = "\n".join(lines)

    destination = _resolve_output(
        output_path or str(source.parent / f"{source.stem}.edl"),
        input_path=source,
        suffixes={".edl"},
    )
    write_receipt = atomic_replace_bytes(
        destination,
        edl_content.encode(),
        validate=lambda candidate: _validate_edl_export(
            candidate,
            expected_edit_count=edit_num - 1,
        ),
        event_format=CONFIG.log_format,
    )
    committed_edit_count = edit_num - 1
    return ToolOutcome(
        text=(
            f"EDL exported ({committed_edit_count} edits): "
            f"{write_receipt.destination}"
        ),
        structured=ExportResult(
            format="edl",
            source=source_reference,
            artifact=_artifact_reference_for_path(
                write_receipt.destination,
                media_type="text/x-cmx3600",
            ),
            receipt=_atomic_receipt_result(
                write_receipt,
                source=source_reference,
            ),
        ),
    )


# ============================================================================
# Category 5: Media Analysis — FFmpeg (8 tools)
# ============================================================================


def _seconds_timecode(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return (
        f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}."
        f"{milliseconds:03d}"
    )


def _bounded_text(value: str) -> str:
    return value[-2000:]


def _raw_summary(lines: list[str]) -> str | None:
    if not lines:
        return None
    return _bounded_text("\n".join(lines))


def _optional_number(
    value: object,
    *,
    label: str,
    failures: list[str],
    allow_fraction: bool = False,
) -> float | None:
    if value is None or value == "":
        return None
    try:
        if allow_fraction and isinstance(value, str) and "/" in value:
            numerator, denominator = value.split("/", 1)
            number = float(numerator) / float(denominator)
        else:
            number = float(value)
        if not isfinite(number):
            raise ValueError
        return number
    except (TypeError, ValueError, ZeroDivisionError):
        failures.append(f"{label}: {value}")
        return None


def _legacy_number(value: object, normalized: float | None) -> float:
    if normalized is not None:
        return normalized
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _stream_record(
    stream: dict[str, Any],
) -> StreamRecord:
    failures: list[str] = []
    raw_index = stream.get("index")
    if isinstance(raw_index, int) and not isinstance(raw_index, bool):
        index = raw_index
    else:
        index = None
        failures.append(
            "index: <missing>" if raw_index is None else f"index: {raw_index}"
        )
    tags = stream.get("tags")
    tag_values = tags if isinstance(tags, dict) else {}
    common = {
        "index": index,
        "codec": stream.get("codec_name"),
        "codec_long_name": stream.get("codec_long_name"),
        "language": str(tag_values.get("language", "")),
        "duration_seconds": _optional_number(
            stream.get("duration"),
            label="duration",
            failures=failures,
        ),
        "bitrate_kbps": (
            value / 1000
            if (
                value := _optional_number(
                    stream.get("bit_rate"),
                    label="bit_rate",
                    failures=failures,
                )
            )
            is not None
            else None
        ),
    }
    codec_type = stream.get("codec_type")
    if codec_type == "video":
        record: StreamRecord = VideoStreamRecord(
            **common,
            codec_type="video",
            width=stream.get("width"),
            height=stream.get("height"),
            frame_rate=_optional_number(
                stream.get("r_frame_rate"),
                label="r_frame_rate",
                failures=failures,
                allow_fraction=True,
            ),
            pixel_format=stream.get("pix_fmt"),
            raw_summary=_raw_summary(failures),
        )
    elif codec_type == "audio":
        sample_rate = _optional_number(
            stream.get("sample_rate"),
            label="sample_rate",
            failures=failures,
        )
        record = AudioStreamRecord(
            **common,
            codec_type="audio",
            sample_rate_hz=int(sample_rate) if sample_rate is not None else None,
            channels=stream.get("channels"),
            channel_layout=stream.get("channel_layout"),
            raw_summary=_raw_summary(failures),
        )
    elif codec_type == "subtitle":
        record = SubtitleStreamRecord(
            **common,
            codec_type="subtitle",
            title=(
                str(tag_values["title"])
                if tag_values.get("title") is not None
                else None
            ),
            raw_summary=_raw_summary(failures),
        )
    else:
        if codec_type in {"data", "attachment"}:
            normalized_codec_type = codec_type
            reason = "unsupported_codec_type"
        elif codec_type is None:
            normalized_codec_type = "unknown"
            reason = "missing_codec_type"
            failures.append("codec_type: <missing>")
        elif isinstance(codec_type, str):
            normalized_codec_type = "unknown"
            reason = "unrecognized_codec_type"
            failures.append(f"codec_type: {codec_type}")
        else:
            normalized_codec_type = "unknown"
            reason = "malformed_codec_type"
            failures.append(f"codec_type: {codec_type}")
        record = UnsupportedStreamRecord(
            **common,
            codec_type=normalized_codec_type,
            reason=reason,
            raw_summary=_raw_summary(failures),
        )
    return record


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=MediaInfoResult,
)
def media_info(path: str) -> ToolOutcome[MediaInfoResult]:
    """Get detailed media file info (codec, resolution, duration, bitrate, etc.).

    Args:
        path: Path to media file
    """
    from .media.ffprobe import probe_file

    source = _resolve_input(path)
    info = probe_file(str(source))
    # Simplify for readability
    fmt = info.get("format", {})
    streams = info.get("streams", [])
    failures: list[str] = []
    duration = _optional_number(
        fmt.get("duration"),
        label="duration",
        failures=failures,
    )
    size = _optional_number(fmt.get("size"), label="size", failures=failures)
    bitrate = _optional_number(
        fmt.get("bit_rate"),
        label="bit_rate",
        failures=failures,
    )
    legacy_duration = _legacy_number(fmt.get("duration"), duration)
    legacy_size = _legacy_number(fmt.get("size"), size)
    legacy_bitrate = _legacy_number(fmt.get("bit_rate"), bitrate)
    summary = {
        "filename": fmt.get("filename"),
        "duration": f"{legacy_duration:.2f}s",
        "size_mb": f"{legacy_size / 1048576:.1f}",
        "bitrate_kbps": f"{legacy_bitrate / 1000:.0f}",
        "format": fmt.get("format_long_name"),
        "streams": [],
    }
    for stream in streams:
        stream_info = {
            "type": stream.get("codec_type"),
            "codec": stream.get("codec_name"),
        }
        if stream.get("codec_type") == "video":
            stream_info.update({
                "width": stream.get("width"),
                "height": stream.get("height"),
                "fps": stream.get("r_frame_rate"),
                "pix_fmt": stream.get("pix_fmt"),
            })
        elif stream.get("codec_type") == "audio":
            stream_info.update({
                "sample_rate": stream.get("sample_rate"),
                "channels": stream.get("channels"),
                "channel_layout": stream.get("channel_layout"),
            })
        summary["streams"].append(stream_info)
    return ToolOutcome(
        text=json.dumps(summary, indent=2),
        structured=MediaInfoResult(
            filename=fmt.get("filename"),
            format=fmt.get("format_long_name"),
            duration_seconds=duration,
            size_mb=size / 1048576 if size is not None else None,
            bitrate_kbps=bitrate / 1000 if bitrate is not None else None,
            streams=[
                _stream_record(stream)
                for stream in streams
            ],
            raw_summary=_raw_summary(failures),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=SilenceDetectionResult,
)
def media_detect_silence(
    path: str,
    noise_threshold: str = "-30dB",
    min_duration: float = 0.5,
) -> ToolOutcome[SilenceDetectionResult]:
    """Detect silent sections in audio/video files.

    Args:
        path: Path to media file
        noise_threshold: Decimal/scientific amplitude or dB scalar (e.g., "-30dB", "0.01", "1e-3"); expressions and filter syntax are rejected
        min_duration: Finite minimum silence duration in seconds, from 0 through 86400
    """
    from .media.ffprobe import detect_silence

    source = _resolve_input(path)
    silences = detect_silence(
        str(source),
        noise_threshold,
        min_duration,
    )
    structured = SilenceDetectionResult(
        noise_threshold=noise_threshold,
        minimum_duration_seconds=min_duration,
        ranges=[
            SilenceRangeRecord(
                start_seconds=item["start"],
                end_seconds=item["end"],
                duration_seconds=item["duration"],
            )
            for item in silences
        ],
    )
    if not silences:
        return ToolOutcome(
            text="No silent sections detected.",
            structured=structured,
        )
    return ToolOutcome(
        text=json.dumps(silences, indent=2),
        structured=structured,
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=BeatDetectionResult,
)
def media_detect_beats(path: str) -> ToolOutcome[BeatDetectionResult]:
    """Detect beat positions in audio/music files.

    Returns beat timestamps that can be used for music-synced editing.

    Args:
        path: Path to audio/video file
    """
    from .media.ffprobe import detect_beats

    source = _resolve_input(path)
    beats = detect_beats(str(source))
    intervals = [
        round(current - previous, 3)
        for previous, current in pairwise(beats)
    ]
    average_interval = (
        sum(intervals) / len(intervals) if intervals else None
    )
    return ToolOutcome(
        text=json.dumps(
            {"beat_count": len(beats), "beats": beats},
            indent=2,
        ),
        structured=BeatDetectionResult(
            beat_count=len(beats),
            beats=[
                BeatRecord(
                    seconds=seconds,
                    timecode=_seconds_timecode(seconds),
                )
                for seconds in beats
            ],
            cadence=BeatCadenceRecord(
                intervals_seconds=intervals,
                average_interval_seconds=average_interval,
                estimated_bpm=(
                    60 / average_interval
                    if average_interval is not None and average_interval > 0
                    else None
                ),
            ),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=LoudnessResult,
)
def media_loudness(path: str) -> ToolOutcome[LoudnessResult]:
    """Analyze audio loudness (EBU R128 / LUFS).

    Returns integrated loudness, loudness range, and true peak.

    Args:
        path: Path to audio/video file
    """
    from .media.ffprobe import _find_ffmpeg, _run_checked

    source = _resolve_input(path)
    command_result = _run_checked(
        [
            _find_ffmpeg(),
            "-i",
            str(source),
            "-af",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ],
        timeout=120,
    )
    legacy_result: dict[str, float] = {}
    result: dict[str, float] = {}
    warnings: list[ParserWarningRecord] = []
    raw_lines: list[str] = []
    fields = (
        ("I:", "LUFS", "integrated_lufs"),
        ("LRA:", "LU", "loudness_range_lu"),
        ("Peak:", "dBFS", "true_peak_dbfs"),
    )
    for raw_line in (command_result.stderr or "").splitlines():
        line = raw_line.strip()
        for marker, unit, field in fields:
            if marker not in line or unit not in line:
                continue
            raw_value = line.split(marker, 1)[1].split(unit, 1)[0].strip()
            try:
                value = float(raw_value)
            except ValueError:
                warnings.append(
                    ParserWarningRecord(
                        kind="malformed_value",
                        field=field,
                        message=f"{field} was not numeric",
                    )
                )
                raw_lines.append(line)
            else:
                legacy_result[field] = value
                if isfinite(value):
                    result[field] = value
                else:
                    warnings.append(
                        ParserWarningRecord(
                            kind="malformed_value",
                            field=field,
                            message=f"{field} was not finite",
                        )
                    )
                    raw_lines.append(line)
            break
        if "warning:" in line.lower():
            warnings.append(
                ParserWarningRecord(
                    kind="command_warning",
                    field=None,
                    message=_bounded_text(line),
                )
            )
    if not legacy_result:
        raise FCPMCPError(
            ErrorCode.OUTPUT_MISSING,
            "FFmpeg returned no loudness summary; the file may have no audio",
        )
    return ToolOutcome(
        text=json.dumps(legacy_result, indent=2),
        structured=LoudnessResult(
            integrated_lufs=result.get("integrated_lufs"),
            loudness_range_lu=result.get("loudness_range_lu"),
            true_peak_dbfs=result.get("true_peak_dbfs"),
            warnings=warnings,
            raw_summary=_raw_summary(raw_lines),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=MediaArtifactResult,
)
def media_extract_thumbnail(
    path: str,
    time: float = 0.0,
    output_path: str = "",
    width: int = 320,
) -> ToolOutcome[MediaArtifactResult]:
    """Extract a frame thumbnail from video at a specific time.

    Args:
        path: Path to video file
        time: Time in seconds to extract frame from
        output_path: Where to save thumbnail (default: auto-generated)
        width: Thumbnail width in pixels
    """
    from .media.ffprobe import extract_thumbnail

    source = _resolve_input(path)
    destination = _resolve_output(
        output_path
        or str(source.parent / f"{source.stem}_thumb_{time:.0f}s.jpg"),
        input_path=source,
        suffixes={".jpg", ".jpeg", ".png"},
    )
    out = extract_thumbnail(
        str(source),
        time,
        str(destination),
        width,
    )
    artifact = _media_artifact_reference(Path(out))
    source_reference = _media_source_artifact_reference(source)
    text = f"Thumbnail saved: {out}"
    return _TextToolOutcome(
        text=text,
        structured=MediaArtifactResult(
            operation="extract_thumbnail",
            source=source_reference,
            artifact=artifact,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=MediaArtifactListResult,
)
def media_extract_thumbnails(
    path: str,
    interval: float = 5.0,
    output_dir: str = "",
    width: int = 320,
) -> ToolOutcome[MediaArtifactListResult]:
    """Extract thumbnails at regular intervals (contact sheet / storyboard).

    Args:
        path: Path to video file
        interval: Seconds between thumbnails
        output_dir: Directory to save thumbnails
        width: Thumbnail width in pixels
    """
    from .media.ffprobe import extract_thumbnails

    source = _resolve_input(path)
    destination = _resolve_output(
        output_dir or str(source.parent / f"{source.stem}_thumbs"),
        input_path=source,
    )
    thumbs = extract_thumbnails(
        str(source),
        interval,
        str(destination),
        width,
    )
    artifacts = [
        _media_artifact_reference(Path(thumbnail))
        for thumbnail in thumbs
    ]
    source_reference = _media_source_artifact_reference(source)
    text = json.dumps(
        {"count": len(thumbs), "thumbnails": thumbs},
        indent=2,
    )
    return _TextToolOutcome(
        text=text,
        structured=MediaArtifactListResult(
            operation="extract_thumbnails",
            source=source_reference,
            requested_count=len(thumbs),
            artifacts=artifacts,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=StreamListResult,
)
def media_list_streams(path: str) -> ToolOutcome[StreamListResult]:
    """List all audio, video, and subtitle streams in a media file.

    Args:
        path: Path to media file
    """
    from .media.ffprobe import get_streams

    source = _resolve_input(path)
    streams = get_streams(str(source))
    result = []
    for index, stream in enumerate(streams):
        result.append({
            "index": index,
            "type": stream.get("codec_type"),
            "codec": stream.get("codec_name"),
            "language": stream.get("tags", {}).get("language", ""),
            "duration": stream.get("duration"),
        })
    return ToolOutcome(
        text=json.dumps(result, indent=2),
        structured=StreamListResult(
            streams=[
                _stream_record(stream)
                for stream in streams
            ],
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=SceneDetectionResult,
)
def media_scene_detect(
    path: str,
    threshold: float = 0.3,
) -> ToolOutcome[SceneDetectionResult]:
    """Detect scene changes in video.

    Useful for automatic clip segmentation.

    Args:
        path: Path to video file
        threshold: Scene change sensitivity (0.0-1.0, lower = more sensitive)
    """
    from .media.ffprobe import _find_ffmpeg, _run_checked

    source = _resolve_input(path)
    command_result = _run_checked(
        [
            _find_ffmpeg(),
            "-i",
            str(source),
            "-vf",
            f"select='gt(scene,{threshold})',showinfo",
            "-f",
            "null",
            "-",
        ],
        timeout=300,
    )
    legacy_scenes: list[dict[str, float]] = []
    scene_changes: list[SceneChangeRecord] = []
    warnings: list[ParserWarningRecord] = []
    raw_lines: list[str] = []
    for raw_line in (command_result.stderr or "").splitlines():
        line = raw_line.strip()
        if "warning:" in line.lower():
            warnings.append(
                ParserWarningRecord(
                    kind="command_warning",
                    field=None,
                    message=_bounded_text(line),
                )
            )
        if "pts_time:" in line:
            raw_time = line.split("pts_time:", 1)[1].split()[0]
            line_failed = False
            try:
                legacy_time_seconds = float(raw_time)
            except ValueError:
                time_seconds = None
                warnings.append(
                    ParserWarningRecord(
                        kind="malformed_value",
                        field="time_seconds",
                        message="scene timestamp was not numeric",
                    )
                )
                line_failed = True
            else:
                legacy_scenes.append({"time": legacy_time_seconds})
                if isfinite(legacy_time_seconds):
                    time_seconds = legacy_time_seconds
                else:
                    time_seconds = None
                    warnings.append(
                        ParserWarningRecord(
                            kind="malformed_value",
                            field="time_seconds",
                            message="scene timestamp was not finite",
                        )
                    )
                    line_failed = True
            score = None
            if "lavfi.scene_score:" in line:
                raw_score = line.split("lavfi.scene_score:", 1)[1].split()[0]
                try:
                    score = float(raw_score)
                    if not isfinite(score):
                        raise ValueError
                except ValueError:
                    score = None
                    warnings.append(
                        ParserWarningRecord(
                            kind="malformed_value",
                            field="score",
                            message="scene score was not numeric",
                        )
                    )
                    line_failed = True
            if line_failed:
                raw_lines.append(line)
            scene_changes.append(
                SceneChangeRecord(
                    time_seconds=time_seconds,
                    timecode=(
                        _seconds_timecode(time_seconds)
                        if time_seconds is not None
                        else None
                    ),
                    score=score,
                )
            )
    return ToolOutcome(
        text=json.dumps(
            {
                "scene_count": len(legacy_scenes),
                "scenes": legacy_scenes,
            },
            indent=2,
        ),
        structured=SceneDetectionResult(
            threshold=threshold,
            scene_count=sum(
                change.time_seconds is not None
                for change in scene_changes
            ),
            scene_changes=scene_changes,
            warnings=warnings,
            raw_summary=_raw_summary(raw_lines),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=MediaArtifactResult,
)
def media_extract_audio(
    path: str,
    output_path: str = "",
    format: str = "wav",
) -> ToolOutcome[MediaArtifactResult]:
    """Extract audio track from a video file.

    Useful for feeding video audio into transcription, analysis, or
    the sheet-music-maker pipeline (basic-pitch → MIDI → notation).

    Args:
        path: Path to video file
        output_path: Where to save audio (default: same dir, .wav extension)
        format: Audio format: wav, mp3, flac (default: wav)
    """
    from .media.ffprobe import _find_ffmpeg, _run_checked

    source = _resolve_input(path)
    if format not in {"wav", "mp3", "flac"}:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            f"Unsupported audio format: {format}",
        )

    output = _resolve_output(
        output_path or str(source.with_suffix(f".{format}")),
        input_path=source,
        suffixes={f".{format}"},
    )

    cmd = [_find_ffmpeg(), "-y", "-i", str(source), "-vn"]
    if format == "wav":
        cmd.extend(["-c:a", "pcm_s16le"])
    elif format == "mp3":
        cmd.extend(["-c:a", "libmp3lame", "-q:a", "2"])
    elif format == "flac":
        cmd.extend(["-c:a", "flac"])
    cmd.append(str(output))

    _run_checked(
        cmd,
        timeout=300,
        expected_outputs=[output],
    )
    artifact = _media_artifact_reference(output)
    source_reference = _media_source_artifact_reference(source)

    size_mb = output.stat().st_size / (1024 * 1024)
    text = json.dumps({
        "audio_file": str(output),
        "format": format,
        "size_mb": f"{size_mb:.1f}",
        "source": str(source),
    }, indent=2)
    return _TextToolOutcome(
        text=text,
        structured=MediaArtifactResult(
            operation="extract_audio",
            source=source_reference,
            artifact=artifact,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.OFFLINE_WRITE,
    safety_hints=OFFLINE_WRITE,
    result_model=MediaArtifactResult,
)
def media_audio_to_midi(
    path: str,
    output_path: str = "",
) -> ToolOutcome[MediaArtifactResult]:
    """Transcribe audio to MIDI using basic-pitch (ML audio transcription).

    Converts audio (from video or standalone) into MIDI note data.
    Returns the MIDI file path and a summary of detected notes.

    Requires basic-pitch: pip install basic-pitch

    Args:
        path: Path to audio file (wav, mp3, flac) or video file
        output_path: Where to save MIDI (default: same dir, .mid extension)
    """
    from .media.ffprobe import _find_ffmpeg, _run_checked

    source = _resolve_input(path)
    inference_source = source

    # If video, extract audio first
    video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.webm'}
    if source.suffix.lower() in video_exts:
        wav_path = _resolve_output(
            str(source.with_suffix(".wav")),
            input_path=source,
            suffixes={".wav"},
        )
        _run_checked(
            [
                _find_ffmpeg(),
                "-y",
                "-i",
                str(source),
                "-vn",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            timeout=300,
            expected_outputs=[wav_path],
        )
        inference_source = wav_path

    try:
        from basic_pitch import ICASSP_2022_MODEL_PATH
        from basic_pitch.inference import predict

        _model_output, midi_data, note_events = predict(
            str(inference_source), model_or_model_path=ICASSP_2022_MODEL_PATH,
        )

        output = _resolve_output(
            output_path or str(inference_source.with_suffix(".mid")),
            input_path=source,
            suffixes={".mid", ".midi"},
        )

        midi_data.write(str(output))
        if not output.is_file() or output.stat().st_size == 0:
            raise FCPMCPError(
                ErrorCode.OUTPUT_MISSING,
                f"basic-pitch did not create a nonempty MIDI file: {output}",
            )
        artifact = _media_artifact_reference(output)
        source_reference = _media_source_artifact_reference(source)

        # Summarize what was detected
        note_count = len(note_events)
        if note_events:
            pitches = [n[2] for n in note_events]
            min_pitch, max_pitch = min(pitches), max(pitches)
            total_dur = max(n[1] for n in note_events) - min(n[0] for n in note_events)
        else:
            min_pitch = max_pitch = 0
            total_dur = 0

        text = json.dumps({
            "midi_file": str(output),
            "notes_detected": note_count,
            "pitch_range": f"MIDI {min_pitch}-{max_pitch}",
            "duration_seconds": f"{total_dur:.1f}",
            "source": str(inference_source),
        }, indent=2)
        return _TextToolOutcome(
            text=text,
            structured=MediaArtifactResult(
                operation="audio_to_midi",
                source=source_reference,
                artifact=artifact,
            ),
        )

    except ImportError as error:
        raise FCPMCPError(
            ErrorCode.DEPENDENCY_MISSING,
            "basic-pitch not installed. Run: pip install basic-pitch",
        ) from error
    except FCPMCPError:
        raise
    except Exception as error:
        logger.exception("Audio transcription failed")
        raise FCPMCPError(
            ErrorCode.COMMAND_FAILED,
            "Audio transcription failed",
        ) from error


# ============================================================================
# Category 11: Puppet Animation (7 tools)
# ============================================================================

@TOOLS.tool(
    tool_class=ToolClass.STATEFUL_WRITE,
    safety_hints=STATEFUL_WRITE,
    result_model=PuppetRigResult,
)
def puppet_create_rig(
    rig_json: str,
) -> ToolOutcome[PuppetRigResult]:
    """Define a puppet character rig from body parts.

    Each part is a separate image (PNG) that gets positioned and layered
    to form a character. Parts can be animated independently.

    Args:
        rig_json: JSON object defining the character:
            {
                "name": "my_character",
                "position": [0, 0],
                "parts": [
                    {
                        "name": "head",
                        "image": "/absolute/path/to/head.png",
                        "position": [0, 200],
                        "scale": 1.0,
                        "rotation": 0,
                        "anchor": [0, -50],
                        "z_order": 5
                    },
                    ...
                ]
            }
            - position: [x, y] offset from character center (y-positive = up)
            - anchor: pivot point for rotation
            - z_order: higher = in front

    Returns:
        JSON summary of the rig (use this to verify before building a scene).
    """
    data = _resolve_rig_images(_load_json_object(rig_json, "rig_json"))
    rig = rig_from_json(data)
    text = json.dumps({
        "name": rig.name,
        "position": list(rig.position),
        "parts": [
            {
                "name": p.name,
                "image": p.image_path,
                "position": list(p.position),
                "scale": p.scale,
                "rotation": p.rotation,
                "anchor": list(p.anchor),
                "z_order": p.z_order,
            }
            for p in rig.parts
        ],
        "status": "rig_valid",
    }, indent=2)
    structured = PuppetRigResult(rig=_puppet_rig_record(rig))
    _persist_puppet_rig(structured)
    return _TextToolOutcome(text=text, structured=structured)


@TOOLS.tool(
    tool_class=ToolClass.STATEFUL_WRITE,
    safety_hints=STATEFUL_WRITE,
    result_model=PuppetRigResult,
)
def puppet_create_humanoid_rig(
    name: str,
    image_dir: str,
    position_x: float = 0.0,
    position_y: float = 0.0,
    scale: float = 1.0,
) -> ToolOutcome[PuppetRigResult]:
    """Create a standard 6-part humanoid rig from a folder of images.

    Expects PNG files named: head.png, body.png, left_arm.png, right_arm.png,
    left_leg.png, right_leg.png in the image directory.

    Parts are auto-positioned for a standard humanoid layout on a 1080p frame.

    Args:
        name: Character name
        image_dir: Absolute path to folder containing part images
        position_x: X position on screen (0 = center)
        position_y: Y position on screen (0 = center)
        scale: Overall scale multiplier
    """
    resolved_image_dir = _resolve_input(image_dir, kind="dir")
    rig = standard_humanoid_rig(
        name,
        str(resolved_image_dir),
        position=(position_x, position_y),
        scale=scale,
    )
    if not rig.parts:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            (
                f"No humanoid part images found in {resolved_image_dir}; "
                "expected head.png, body.png, left_arm.png, right_arm.png, "
                "left_leg.png, or right_leg.png"
            ),
        )
    found = [p.name for p in rig.parts]
    missing = [n for n in ["head", "body", "left_arm", "right_arm", "left_leg", "right_leg"] if n not in found]
    result = {
        "name": rig.name,
        "position": list(rig.position),
        "parts_found": found,
        "parts_missing": missing,
        "status": "rig_valid",
    }
    text = json.dumps(result, indent=2)
    structured = PuppetRigResult(rig=_puppet_rig_record(rig))
    _persist_puppet_rig(structured)
    return _TextToolOutcome(text=text, structured=structured)


@TOOLS.tool(
    tool_class=ToolClass.STATEFUL_WRITE,
    safety_hints=STATEFUL_WRITE,
    result_model=PuppetBuildResult,
)
def puppet_build_scene(
    rigs_json: str,
    duration: str = "300300/30000s",
    project_name: str = "Puppet Animation",
    output_path: str = "",
) -> ToolOutcome[PuppetBuildResult]:
    """Build an FCPXML timeline from one or more puppet rigs.

    Each rig's parts become layered connected clips with transforms applied.
    Import the resulting .fcpxml into FCP to see the assembled characters.

    Args:
        rigs_json: JSON array of rig definitions (same format as puppet_create_rig).
            Each rig: {"name": str, "position": [x, y], "parts": [...]}
        duration: Scene duration in FCPXML time (default 10 seconds at 29.97fps)
        project_name: Project name
        output_path: Where to save (default: ~/Movies/<project_name>.fcpxml)
    """
    _require_puppet_project_name(project_name)
    requested_duration = duration
    duration = _parse_positive_time(
        duration,
        "duration",
    ).to_fcpxml()
    rigs_data = _load_rigs(rigs_json)

    builder = PuppetSceneBuilder(duration=duration)
    rigs = [rig_from_json(rig_data) for rig_data in rigs_data]
    rig_records = [_puppet_rig_record(rig) for rig in rigs]
    for rig in rigs:
        builder.add_rig(rig)

    gen = builder.build(project_name=project_name)

    receipt, committed_project, animation_records = _save_puppet_generation(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
        expected_project=project_name,
        rigs=rigs,
        animations=[],
    )

    total_parts = sum(len(rig.parts) for rig in rigs)
    text = json.dumps({
        "file": str(receipt.destination),
        "rigs": len(rigs),
        "total_parts": total_parts,
        "duration": requested_duration,
        "status": "scene_built",
    }, indent=2)
    return _TextToolOutcome(
        text=text,
        structured=PuppetBuildResult(
            operation="build_scene",
            project=committed_project,
            rigs=rig_records,
            animations=animation_records,
            duration=duration,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.STATEFUL_WRITE,
    safety_hints=STATEFUL_WRITE,
    result_model=PuppetBuildResult,
)
def puppet_animate(
    rigs_json: str,
    animations_json: str,
    duration: str = "300300/30000s",
    project_name: str = "Puppet Animation",
    output_path: str = "",
) -> ToolOutcome[PuppetBuildResult]:
    """Build a puppet scene with custom keyframe animations.

    Args:
        rigs_json: JSON array of rig definitions
        animations_json: JSON array of animations:
            [
                {
                    "part": "head",
                    "property": "position",
                    "keyframes": [
                        {"time": "0s", "value": [0, 200], "interp": "smooth2"},
                        {"time": "150150/30000s", "value": [20, 210], "interp": "smooth2"},
                        {"time": "300300/30000s", "value": [0, 200], "interp": "smooth2"}
                    ]
                },
                {
                    "part": "left_arm",
                    "property": "rotation",
                    "keyframes": [
                        {"time": "0s", "value": 0},
                        {"time": "150150/30000s", "value": 45},
                        {"time": "300300/30000s", "value": 0}
                    ]
                }
            ]
            property: "position" (value=[x,y]), "rotation" (value=degrees), "scale" (value=[sx,sy])
            interp: "smooth2" (default, ease), "linear", "hold"
        duration: Scene duration
        project_name: Project name
        output_path: Where to save
    """
    _require_puppet_project_name(project_name)
    requested_duration = duration
    duration = _parse_positive_time(
        duration,
        "duration",
    ).to_fcpxml()
    rigs_data = _load_rigs(rigs_json)
    anims_data = _load_json_list(animations_json, "animations_json")
    if not anims_data:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "animations_json must contain at least one animation",
        )

    builder = PuppetSceneBuilder(duration=duration)
    rigs = [rig_from_json(rig_data) for rig_data in rigs_data]
    rig_records = [_puppet_rig_record(rig) for rig in rigs]
    for rig in rigs:
        builder.add_rig(rig)
    part_names = {
        part["name"]
        for rig_data in rigs_data
        for part in rig_data["parts"]
    }

    # Parse animations
    animations: list[PartAnimation] = []
    for index, ad in enumerate(anims_data):
        if (
            not isinstance(ad, dict)
            or not isinstance(ad.get("part"), str)
            or ad.get("property") not in {"position", "rotation", "scale"}
            or not isinstance(ad.get("keyframes"), list)
            or not ad["keyframes"]
        ):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                (
                    f"animations_json[{index}] must contain part, a supported "
                    "property, and a keyframes array"
                ),
            )
        if ad["part"] not in part_names:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                f"Animation part '{ad['part']}' not found in any rig",
            )
        keyframes = []
        for keyframe_index, kf in enumerate(ad["keyframes"]):
            if (
                not isinstance(kf, dict)
                or "time" not in kf
                or "value" not in kf
            ):
                raise FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    (
                        f"animations_json[{index}].keyframes"
                        f"[{keyframe_index}] must contain time and value"
                    ),
                )
            canonical_keyframe_time = _parse_nonnegative_time(
                str(kf["time"]),
                (
                    f"animations_json[{index}].keyframes"
                    f"[{keyframe_index}].time"
                ),
            ).to_fcpxml()
            val = kf["value"]
            if ad["property"] == "rotation":
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    raise FCPMCPError(
                        ErrorCode.INVALID_ARGUMENTS,
                        (
                            f"animations_json[{index}].keyframes"
                            f"[{keyframe_index}].value must be numeric"
                        ),
                    )
            elif not (
                isinstance(val, list)
                and len(val) == 2
                and all(
                    isinstance(item, (int, float))
                    and not isinstance(item, bool)
                    for item in val
                )
            ):
                raise FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    (
                        f"animations_json[{index}].keyframes"
                        f"[{keyframe_index}].value must be a two-number array"
                    ),
                )
            if kf.get("interp", "smooth2") not in {"smooth2", "linear", "hold"}:
                raise FCPMCPError(
                    ErrorCode.INVALID_ARGUMENTS,
                    (
                        f"animations_json[{index}].keyframes"
                        f"[{keyframe_index}].interp is unsupported"
                    ),
                )
            if isinstance(val, list):
                val = tuple(val)
            keyframes.append(Keyframe(
                time=canonical_keyframe_time,
                value=val,
                interp=kf.get("interp", "smooth2"),
            ))
        animation = PartAnimation(
            part_name=ad["part"],
            property_name=ad["property"],
            keyframes=keyframes,
        )
        builder.add_animation(animation)
        animations.append(animation)

    gen = builder.build(project_name=project_name)
    receipt, committed_project, animation_records = _save_puppet_generation(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
        expected_project=project_name,
        rigs=rigs,
        animations=animations,
    )

    text = json.dumps({
        "file": str(receipt.destination),
        "rigs": len(rigs),
        "animations": len(animations),
        "duration": requested_duration,
        "status": "animated_scene_built",
    }, indent=2)
    return _TextToolOutcome(
        text=text,
        structured=PuppetBuildResult(
            operation="animate",
            project=committed_project,
            rigs=rig_records,
            animations=animation_records,
            duration=duration,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.STATEFUL_WRITE,
    safety_hints=STATEFUL_WRITE,
    result_model=PuppetBuildResult,
)
def puppet_preset_motion(
    rig_json: str,
    preset: str = "idle",
    duration: str = "300300/30000s",
    project_name: str = "Puppet Animation",
    output_path: str = "",
    cycles: int = 3,
    intensity: float = 1.0,
) -> ToolOutcome[PuppetBuildResult]:
    """Build a puppet scene with a preset motion applied.

    Available presets:
    - "idle": Subtle breathing/sway (keeps character alive)
    - "bounce": Vertical bouncing
    - "walk": Full walk cycle (arms, legs, body bob)
    - "talk": Mouth movement + head bob
    - "wave": Arm waving (applies to left_arm)

    Args:
        rig_json: JSON rig definition
        preset: Motion preset name
        duration: Scene duration
        project_name: Project name
        output_path: Where to save
        cycles: Number of motion cycles (more = faster movement)
        intensity: Scale factor for motion amplitude (0.5 = subtle, 2.0 = exaggerated)
    """
    _require_puppet_project_name(project_name)
    requested_duration = duration
    duration = _parse_positive_time(
        duration,
        "duration",
    ).to_fcpxml()
    if cycles <= 0 or intensity <= 0:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "cycles and intensity must be greater than zero",
        )
    rig_data = _resolve_rig_images(
        _load_json_object(rig_json, "rig_json")
    )
    rig = rig_from_json(rig_data)

    builder = PuppetSceneBuilder(duration=duration)
    builder.add_rig(rig)

    # Generate preset animations
    if preset == "idle":
        anims = preset_idle(rig, duration, breathe_amount=8.0 * intensity, sway_amount=3.0 * intensity)
    elif preset == "bounce":
        # Apply bounce to body or first part
        target = rig.get_part("body") or rig.get_part("torso") or (rig.parts[0] if rig.parts else None)
        anims = [preset_bounce(target, duration, amplitude=20.0 * intensity, cycles=cycles)] if target else []
    elif preset == "walk":
        anims = preset_walk(
            rig, duration,
            stride=100.0 * intensity,
            bob_height=15.0 * intensity,
            arm_swing=30.0 * intensity,
            leg_swing=35.0 * intensity,
            cycles=cycles,
        )
    elif preset == "talk":
        anims = preset_talk(rig, duration, jaw_range=15.0 * intensity, head_bob=5.0 * intensity)
    elif preset == "wave":
        arm = rig.get_part("left_arm") or rig.get_part("right_arm")
        anims = [preset_wave(arm, duration, angle_range=45.0 * intensity, cycles=cycles)] if arm else []
    else:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            (
                f"Unknown preset: {preset}. "
                "Available: idle, bounce, walk, talk, wave"
            ),
        )

    if not anims:
        raise FCPMCPError(
            ErrorCode.TARGET_NOT_FOUND,
            f"Preset '{preset}' has no compatible parts in rig '{rig.name}'",
        )
    for anim in anims:
        builder.add_animation(anim)

    gen = builder.build(project_name=project_name)
    rig_record = _puppet_rig_record(rig)
    receipt, committed_project, animation_records = _save_puppet_generation(
        gen,
        output_path,
        default_name=f"{project_name}.fcpxml",
        expected_project=project_name,
        rigs=[rig],
        animations=anims,
    )

    text = json.dumps({
        "file": str(receipt.destination),
        "preset": preset,
        "animations_applied": len(anims),
        "parts_animated": [a.part_name for a in anims],
        "duration": requested_duration,
        "status": "preset_applied",
    }, indent=2)
    return _TextToolOutcome(
        text=text,
        structured=PuppetBuildResult(
            operation="preset_motion",
            project=committed_project,
            rigs=[rig_record],
            animations=animation_records,
            duration=duration,
            destination=_artifact_reference(receipt),
            receipt=_receipt_result(receipt),
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.STATEFUL_WRITE,
    safety_hints=STATEFUL_WRITE,
    result_model=PuppetMultiSceneResult,
)
def puppet_multi_scene(
    rigs_json: str,
    scenes_json: str,
    project_name: str = "Puppet Multi-Scene",
    output_path: str = "",
) -> ToolOutcome[PuppetMultiSceneResult]:
    """Build a multi-scene puppet animation with different presets per scene.

    Generates one FCPXML per scene. Useful for storyboarding a sequence.

    Args:
        rigs_json: JSON array of rig definitions (shared across scenes)
        scenes_json: JSON array of scene definitions:
            [
                {"name": "intro", "duration": "300300/30000s", "preset": "idle"},
                {"name": "greeting", "duration": "150150/30000s", "preset": "wave"},
                {"name": "walking", "duration": "600600/30000s", "preset": "walk", "cycles": 4}
            ]
        project_name: Base project name (scenes get suffixed)
        output_path: Output directory (default: ~/Movies/)
    """
    _require_puppet_project_name(project_name)
    rigs_data = _load_rigs(rigs_json)
    scenes_data = _load_json_list(scenes_json, "scenes_json")
    if not scenes_data:
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "scenes_json must contain at least one scene",
        )
    supported_presets = {"idle", "walk", "talk", "wave", "bounce"}
    normalized_scene_names: list[str] = []
    canonical_scene_durations: list[str] = []
    for index, scene in enumerate(scenes_data):
        if not isinstance(scene, dict):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"scenes_json[{index}] must be an object",
            )
        raw_scene_name = scene.get("name", f"scene_{index + 1}")
        if isinstance(raw_scene_name, str):
            scene_name = raw_scene_name
        elif (
            isinstance(raw_scene_name, (int, float))
            and not isinstance(raw_scene_name, bool)
            and (
                not isinstance(raw_scene_name, float)
                or isfinite(raw_scene_name)
            )
        ):
            scene_name = str(raw_scene_name)
        else:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                (
                    f"scenes_json[{index}].name must be a nonempty "
                    "string or finite number"
                ),
            )
        if not scene_name:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"scenes_json[{index}].name must not be empty",
            )
        normalized_scene_names.append(scene_name)
        scene_duration = scene.get("duration", "300300/30000s")
        if not isinstance(scene_duration, str):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"scenes_json[{index}].duration must be a string",
            )
        canonical_scene_durations.append(
            _parse_positive_time(
                scene_duration,
                f"scenes_json[{index}].duration",
            ).to_fcpxml()
        )
        preset = scene.get("preset", "idle")
        if not isinstance(preset, str) or preset not in supported_presets:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"Unknown scene preset: {preset}",
            )
        cycles = scene.get("cycles", 3)
        if (
            not isinstance(cycles, int)
            or isinstance(cycles, bool)
            or cycles <= 0
        ):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"scenes_json[{index}].cycles must be a positive integer",
            )
        intensity = scene.get("intensity", 1.0)
        if (
            not isinstance(intensity, (int, float))
            or isinstance(intensity, bool)
            or not isfinite(intensity)
            or intensity <= 0
        ):
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"scenes_json[{index}].intensity must be positive and finite",
            )

    out_dir = _resolve_output(output_path or str(CONFIG.output_dir))
    if not out_dir.is_dir():
        raise FCPMCPError(
            ErrorCode.INVALID_PATH,
            f"Expected an existing output directory: {out_dir}",
        )
    out_dir = out_dir.resolve()
    scene_destinations: list[Path] = []
    for index, scene_name in enumerate(normalized_scene_names):
        full_name = f"{project_name}_{scene_name}"
        destination = _resolve_output(
            str(out_dir / f"{full_name}.fcpxml"),
            default_name=f"{full_name}.fcpxml",
            suffixes={".fcpxml"},
        )
        if destination.parent != out_dir:
            raise FCPMCPError(
                ErrorCode.INVALID_ARGUMENTS,
                f"scenes_json[{index}].name escapes the output directory",
            )
        scene_destinations.append(destination)
    if len(set(scene_destinations)) != len(scene_destinations):
        raise FCPMCPError(
            ErrorCode.INVALID_ARGUMENTS,
            "Scene names resolve to duplicate output destinations",
        )
    _preflight_scene_destination_aliases(
        out_dir,
        scene_destinations,
    )

    prepared_scenes: list[
        tuple[
            object,
            str,
            str,
            str,
            list[PuppetRigRecord],
            _PreparedPuppetGeneration,
        ]
    ] = []
    for i, scene in enumerate(scenes_data):
        raw_scene_name = scene.get("name", f"scene_{i+1}")
        scene_name = normalized_scene_names[i]
        scene_duration = canonical_scene_durations[i]
        scene_preset = scene.get("preset", "idle")
        scene_cycles = scene.get("cycles", 3)
        scene_intensity = scene.get("intensity", 1.0)

        builder = PuppetSceneBuilder(duration=scene_duration)
        scene_rigs: list[PuppetRig] = []
        scene_animations: list[PartAnimation] = []

        for rd in rigs_data:
            rig = rig_from_json(rd)
            builder.add_rig(rig)
            scene_rigs.append(rig)

            # Apply preset
            if scene_preset == "idle":
                anims = preset_idle(rig, scene_duration, breathe_amount=8.0 * scene_intensity)
            elif scene_preset == "walk":
                anims = preset_walk(rig, scene_duration, cycles=scene_cycles)
            elif scene_preset == "talk":
                anims = preset_talk(rig, scene_duration)
            elif scene_preset == "wave":
                arm = rig.get_part("left_arm") or rig.get_part("right_arm")
                anims = [preset_wave(arm, scene_duration, cycles=scene_cycles)] if arm else []
            elif scene_preset == "bounce":
                target = rig.get_part("body") or rig.get_part("torso")
                anims = [preset_bounce(target, scene_duration, cycles=scene_cycles)] if target else []
            else:
                anims = []

            for anim in anims:
                builder.add_animation(anim)
                scene_animations.append(anim)

        if not scene_animations:
            raise FCPMCPError(
                ErrorCode.TARGET_NOT_FOUND,
                (
                    f"Preset '{scene_preset}' has no compatible parts "
                    f"in scene '{scene_name}'"
                ),
            )
        full_name = f"{project_name}_{scene_name}"
        gen = builder.build(project_name=full_name)
        rig_records = [
            _puppet_rig_record(rig)
            for rig in scene_rigs
        ]
        prepared = _prepare_puppet_generation(
            gen,
            str(scene_destinations[i]),
            default_name=f"{full_name}.fcpxml",
            expected_project=full_name,
            rigs=scene_rigs,
            animations=scene_animations,
        )
        prepared_scenes.append(
            (
                raw_scene_name,
                scene_name,
                scene_preset,
                scene_duration,
                rig_records,
                prepared,
            )
        )

    committed_scenes: list[
        tuple[
            object,
            str,
            str,
            str,
            list[PuppetRigRecord],
            _PreparedPuppetGeneration,
            FCPXMLTransactionReceipt,
            str,
            list[PuppetAnimationRecord],
        ]
    ] = []
    for (
        raw_scene_name,
        scene_name,
        scene_preset,
        scene_duration,
        rig_records,
        prepared,
    ) in prepared_scenes:
        receipt, committed_project, animation_records = (
            _commit_puppet_generation(prepared)
        )
        committed_scenes.append(
            (
                raw_scene_name,
                scene_name,
                scene_preset,
                scene_duration,
                rig_records,
                prepared,
                receipt,
                committed_project,
                animation_records,
            )
        )

    results = []
    scene_artifacts: list[PuppetSceneArtifactRecord] = []
    for (
        raw_scene_name,
        scene_name,
        scene_preset,
        scene_duration,
        rig_records,
        prepared,
        receipt,
        committed_project,
        animation_records,
    ) in committed_scenes:
        final_artifact = _artifact_reference_for_path(
            receipt.destination,
            media_type="application/vnd.apple.fcpxml+xml",
        )
        if (
            final_artifact.path != str(receipt.destination)
            or final_artifact.sha256 != receipt.output_sha256
        ):
            _raise_validation_failure(
                "Committed puppet artifact no longer matches its receipt"
            )
        final_project, final_animations = _puppet_candidate_evidence(
            receipt.destination,
            expected_project=prepared.expected_project,
            rigs=prepared.rigs,
            animations=prepared.animations,
        )
        if (
            final_project != committed_project
            or final_animations != animation_records
        ):
            _raise_validation_failure(
                "Committed puppet artifact evidence changed after commit"
            )
        results.append({
            "scene": raw_scene_name,
            "file": str(receipt.destination),
            "preset": scene_preset,
        })
        scene_artifacts.append(
            PuppetSceneArtifactRecord(
                operation="multi_scene",
                scene=scene_name,
                preset=scene_preset,
                project=committed_project,
                rigs=rig_records,
                animations=animation_records,
                duration=scene_duration,
                destination=final_artifact,
                receipt=_receipt_result(receipt),
            )
        )

    text = json.dumps({
        "scenes_created": len(results),
        "files": results,
        "status": "multi_scene_built",
    }, indent=2)
    return _TextToolOutcome(
        text=text,
        structured=PuppetMultiSceneResult(
            scene_count=len(results),
            artifacts=scene_artifacts,
        ),
    )


@TOOLS.tool(
    tool_class=ToolClass.INSPECT,
    safety_hints=OFFLINE_READ,
    result_model=PuppetPresetListResult,
)
def puppet_list_presets() -> ToolOutcome[PuppetPresetListResult]:
    """List all available puppet animation presets with descriptions.

    Returns details on each preset, what body parts it uses,
    and what parameters it accepts.
    """
    presets = {
        "idle": {
            "description": "Subtle breathing and sway — keeps the character looking alive",
            "parts_used": ["body/torso", "head"],
            "parameters": {"breathe_amount": 8.0, "sway_amount": 3.0},
            "good_for": "Background characters, dialogue scenes, any time a character is standing still",
        },
        "bounce": {
            "description": "Vertical bouncing motion on a single part",
            "parts_used": ["body/torso (or first available part)"],
            "parameters": {"amplitude": 20.0, "cycles": 3},
            "good_for": "Excited characters, reactions, comedic emphasis",
        },
        "walk": {
            "description": "Full walk cycle with arm swing, leg swing, and body bob",
            "parts_used": ["body/torso", "head", "left_arm", "right_arm", "left_leg", "right_leg"],
            "parameters": {"stride": 100.0, "bob_height": 15.0, "arm_swing": 30.0, "leg_swing": 35.0, "cycles": 3},
            "good_for": "Characters walking in place (combine with position keyframes for actual movement)",
        },
        "talk": {
            "description": "Talking animation with mouth movement and subtle head bob",
            "parts_used": ["mouth/jaw", "head"],
            "parameters": {"jaw_range": 15.0, "head_bob": 5.0, "tempo": 4.0},
            "good_for": "Dialogue scenes, narration, any speaking character",
        },
        "wave": {
            "description": "Arm waving rotation",
            "parts_used": ["left_arm (or right_arm)"],
            "parameters": {"angle_range": 45.0, "cycles": 2},
            "good_for": "Greetings, goodbyes, getting attention",
        },
    }
    return ToolOutcome(
        text=json.dumps(presets, indent=2),
        structured=PuppetPresetListResult(
            presets=[
                PuppetPresetRecord(
                    name=name,
                    description=details["description"],
                    parts=details["parts_used"],
                    parameters=[
                        PuppetPresetParameterRecord(
                            name=parameter,
                            default=default,
                        )
                        for parameter, default in details["parameters"].items()
                    ],
                    usage=details["good_for"],
                )
                for name, details in presets.items()
            ],
        ),
    )


# ============================================================================
# MCP Prompts (5) — pre-baked flows that wrap the most common tool sequences
# ============================================================================


def _tool_call_block(name: str, arguments: dict[str, Any]) -> str:
    """Render one machine-valid MCP call for prompt consumers."""
    payload = json.dumps(
        {"name": name, "arguments": arguments},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"```tool-call\n{payload}\n```"


@PROMPTS.prompt(
    name="qc-check",
    description="Run the structural FCPXML QC report and interpret its Markdown results.",
    dependencies={"fcpxml_qc_report"},
)
def prompt_qc_check(path: str) -> str:
    """Run qc report, then explain what needs attention."""
    qc_call = _tool_call_block("fcpxml_qc_report", {"path": path})
    return (
        f"Run the structural QC report on {path!r}:\n\n"
        f"{qc_call}\n\n"
        "The tool returns Markdown covering validation, timeline statistics, gaps, "
        "flash frames, duplicate sources, and pacing. For every reported section, tell me:\n"
        "  1. How many items were flagged.\n"
        "  2. Whether a registered tool can address it, without claiming that the "
        "aggregate report checked media links, frame rates, audio levels, or safe zones.\n"
        "  3. Whether it requires manual intervention in Final Cut Pro.\n\n"
        "End with a short prioritized checklist of the next 3 actions."
    )


@PROMPTS.prompt(
    name="rough-cut",
    description="Assemble a rough cut from a list of clips, optionally target a duration.",
    dependencies={"fcpxml_auto_rough_cut", "fcpxml_qc_report"},
)
def prompt_rough_cut(clips_json: str, target_duration: str = "") -> str:
    """Auto-assemble a rough cut, then QC it."""
    target_clause = (
        f" targeting a total duration of {target_duration}"
        if target_duration
        else " using all clips"
    )
    rough_cut_call = _tool_call_block(
        "fcpxml_auto_rough_cut",
        {
            "clips_json": clips_json,
            "target_duration": target_duration,
        },
    )
    qc_call = _tool_call_block(
        "fcpxml_qc_report",
        {"path": "<path returned by fcpxml_auto_rough_cut>"},
    )
    return (
        f"Assemble a rough cut from the clips in:\n\n{clips_json}\n\n"
        f"Build the timeline{target_clause}:\n\n"
        f"{rough_cut_call}\n\n"
        "Then substitute the returned output path in this call:\n\n"
        f"{qc_call}\n\n"
        "Surface structural validation, flash-frame, gap, duplicate-source, and pacing "
        "results. Return the final output path and a one-line assembly summary. Do not "
        "run gap filling until an existing fill asset resource ID has been selected."
    )


@PROMPTS.prompt(
    name="cleanup",
    description="Prepare one reviewable transaction that fixes flash frames and fills gaps.",
    dependencies={"fcpxml_workflow_prepare"},
)
def prompt_cleanup(
    path: str,
    fill_asset_ref: str,
    output_path: str = "",
) -> str:
    """Prepare a transactional flash-frame and gap cleanup for review."""
    destination = (
        output_path
        or "<choose an explicit destination path before preparing>"
    )
    prepare_call = _tool_call_block(
        "fcpxml_workflow_prepare",
        {
            "schema_version": "1",
            "source_path": path,
            "destination_path": destination,
            "operations": [
                {
                    "kind": "fix_flash_frames",
                    "min_frames": 3,
                    "frame_duration": "1001/30000s",
                },
                {
                    "kind": "fill_gaps",
                    "fill_ref": fill_asset_ref,
                    "fill_name": "Fill",
                },
            ],
        },
    )
    destination_instruction = (
        f"Use the explicit destination {destination!r}."
        if output_path
        else (
            "Replace `<choose an explicit destination path before preparing>` "
            "with a policy-allowed `.fcpxml` destination."
        )
    )
    return (
        f"Prepare one transactional cleanup of {path!r} using existing asset "
        f"resource {fill_asset_ref!r}. {destination_instruction}\n\n"
        f"{prepare_call}\n\n"
        "The prepare call changes only private workflow evidence; it does not alter "
        "the destination. Review the returned summary, warnings, hashes, and `diff_uri`.\n\n"
        "Show that evidence and the returned `candidate_sha256` to the user. Only "
        "after the user explicitly approves that exact candidate, call "
        "`fcpxml_workflow_commit` with the returned run ID and set "
        "`expected_candidate_sha256` to that reviewed `candidate_sha256`. Never "
        "approve or commit automatically."
    )


@PROMPTS.prompt(
    name="youtube-chapters",
    description="Extract FCPXML markers and emit a YouTube chapter timestamp blob.",
    dependencies={"fcpxml_list_markers"},
)
def prompt_youtube_chapters(path: str) -> str:
    """Convert FCPXML markers to a YouTube description chapter blob."""
    marker_call = _tool_call_block(
        "fcpxml_list_markers",
        {"path": path},
    )
    return (
        f"Turn the markers in {path!r} into a YouTube chapter list.\n\n"
        "Get every marker with its start time:\n\n"
        f"{marker_call}\n\n"
        "Then:\n"
        "  2. Sort by start time ascending. Drop markers before 00:00.\n"
        "  3. Format each as `HH:MM:SS Title` (or `MM:SS Title` if the video is under an "
        "hour). The first entry MUST start at `00:00` — if the earliest marker is later, "
        "prepend a `00:00 Intro` line.\n"
        "  4. Return the blob as a single code block ready to paste into a YouTube "
        "description. Below it, note how many markers were used and flag any that looked "
        "like internal notes (e.g., TODO/FIXME) that were skipped."
    )


@PROMPTS.prompt(
    name="beat-sync",
    description="Detect beats and use their median cadence for an approximate rough cut.",
    dependencies={"media_detect_beats", "fcpxml_auto_rough_cut"},
)
def prompt_beat_sync(audio_path: str, clips_json: str, project_name: str = "Beat Sync") -> str:
    """Detect beats and use their cadence to constrain rough-cut clip length."""
    beat_call = _tool_call_block(
        "media_detect_beats",
        {"path": audio_path},
    )
    rough_cut_call = _tool_call_block(
        "fcpxml_auto_rough_cut",
        {
            "clips_json": clips_json,
            "max_clip_duration": "<median inter-beat interval as FCPXML time>",
            "project_name": project_name,
        },
    )
    marker_call = _tool_call_block(
        "fcpxml_batch_add_markers",
        {
            "path": "<path returned by fcpxml_auto_rough_cut>",
            "markers_json": (
                '[{"clip_name":"<resolved clip name>","start":"0s",'
                '"value":"Beat 1"}]'
            ),
        },
    )
    qc_call = _tool_call_block(
        "fcpxml_qc_report",
        {"path": "<path returned by fcpxml_batch_add_markers>"},
    )
    return (
        f"Build a beat-informed cut using audio {audio_path!r} and clips:\n\n"
        f"{clips_json}\n\n"
        "1. Detect beat timestamps:\n\n"
        f"{beat_call}\n\n"
        "2. Compute the median positive interval between beats and serialize it as "
        "FCPXML rational time, then substitute it here:\n\n"
        f"{rough_cut_call}\n\n"
        "3. Resolve real clip names in the generated timeline and build one marker "
        "entry per beat before calling:\n\n"
        f"{marker_call}\n\n"
        "4. Substitute the marker tool's returned path and run:\n\n"
        f"{qc_call}\n\n"
        "Report the final path and beat count. v0.2.1 cannot pass individual cut points "
        "to the rough-cut tool, so describe this as cadence approximation, not exact "
        "beat-synced editing."
    )


# ============================================================================
# Entry point
# ============================================================================

WORKFLOW_RUNTIME = register_workflow_surface(CONFIG, TOOLS, RESOURCES)
mcp = build_mcp_server(CONFIG, TOOLS, PROMPTS, RESOURCES)
