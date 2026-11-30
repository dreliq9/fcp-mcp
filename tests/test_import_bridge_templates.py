"""Effect/template policy of the import bridge (runs without Final Cut Pro)."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest

from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcp_control import import_bridge as bridge
from fcp_mcp.motion.library import TemplateRoot


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    user = tmp_path / "Motion Templates.localized"
    pe = tmp_path / "App" / "PETemplates.localized"
    other = tmp_path / "App" / "Templates.localized"
    files = [
        user / "Effects.localized/Vendor/Look/Look.moef",
        user / "Titles.localized/Vendor/Steps/Steps.moti",
        pe / "Titles.localized/Simple.localized/Plain.localized/Plain.moti",
        other / "Generators.localized/Solids.localized/Grid.localized/Grid.motn",
        other / "Transitions.localized/Wipes.localized/Wipe.localized/Wipe.motr",
    ]
    for file in files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("<ozml/>", encoding="utf-8")
    monkeypatch.setattr(
        bridge,
        "template_roots",
        lambda: [
            TemplateRoot("user", user, "Motion Templates"),
            TemplateRoot("built-in", pe, pe.name),
            TemplateRoot("built-in", other, other.name),
        ],
    )
    return {"user": user, "pe": pe, "other": other, "tmp": tmp_path}


def _document(*effects: dict[str, str]) -> ElementTree.Element:
    root = ElementTree.Element("fcpxml", {"version": "1.11"})
    resources = ElementTree.SubElement(root, "resources")
    for index, attributes in enumerate(effects, start=1):
        ElementTree.SubElement(resources, "effect", {"id": f"r{index}", **attributes})
    return root


def test_user_builtin_generator_transition_fxplug_and_native_uids_pass(roots):
    root = _document(
        {"name": "Look", "uid": "~/Effects.localized/Vendor/Look/Look.moef"},
        {"name": "Steps", "uid": "~/Titles.localized/Vendor/Steps/Steps.moti",
         "src": (roots["user"] / "Titles.localized/Vendor/Steps/Steps.moti").as_uri()},
        {"name": "Plain", "uid": ".../Titles.localized/Simple.localized/Plain.localized/Plain.moti"},
        {"name": "Grid",
         "uid": ".../Generators.localized/Solids.localized/Grid.localized/Grid.motn"},
        {"name": "Wipe", "uid": ".../Transitions.localized/Wipes.localized/Wipe.localized/Wipe.motr"},
        {"name": "Plug", "uid": "FxPlug:7E2022A5-202B-4EEB-A311-AC2B585D01B0"},
        {"name": "Blur", "uid": "FFGaussianBlur"},
    )

    bridge.check_effects(root)

    effects = root.findall("resources/effect")
    assert all(effect.get("src") is None for effect in effects)
    assert effects[0].get("uid") == (
        "~/Effects.localized/Vendor/Look/Look.moef"
    )


def test_missing_templates_are_listed_together(roots):
    root = _document(
        {"name": "Gone", "uid": "~/Titles.localized/Vendor/Gone/Gone.moti"},
        {"name": "Plain", "uid": ".../Titles.localized/Simple.localized/Plain.localized/Plain.moti"},
        {"name": "Absent", "uid": ".../Effects.localized/Absent.localized/Absent.moef"},
    )

    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(root)

    assert caught.value.code is ErrorCode.DEPENDENCY_MISSING
    assert caught.value.details["missing"] == [
        "Gone (~/Titles.localized/Vendor/Gone/Gone.moti)",
        "Absent (.../Effects.localized/Absent.localized/Absent.moef)",
    ]


def test_builtin_uid_does_not_resolve_in_user_folder(roots):
    root = _document({"name": "Look", "uid": ".../Effects.localized/Vendor/Look/Look.moef"})
    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(root)
    assert caught.value.code is ErrorCode.DEPENDENCY_MISSING


@pytest.mark.parametrize(
    "attributes",
    [
        {"uid": "~/../escape.moti"},
        {"uid": ".../Titles.localized/x.txt"},
        {"uid": "/absolute/Thing.moti"},
        {"uid": "FxPlug:not-a-uuid"},
        {"uid": "Native", "src": "file:///tmp/Native.moti"},
        {"uid": "~/Effects.localized/Vendor/Look/Look.moef", "src": "file:///tmp/Other.moef"},
    ],
)
def test_unsupported_effect_forms(roots, attributes):
    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(_document({"name": "X", **attributes}))
    assert caught.value.code is ErrorCode.UNSUPPORTED_CONTRACT


def test_symlink_escaping_a_root_is_unsupported(roots):
    outside = roots["tmp"] / "outside.moef"
    outside.write_text("<ozml/>", encoding="utf-8")
    (roots["user"] / "Effects.localized/Escape.moef").symlink_to(outside)
    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(_document({"name": "E", "uid": "~/Effects.localized/Escape.moef"}))
    assert caught.value.code is ErrorCode.UNSUPPORTED_CONTRACT


def test_documents_without_effects_need_no_template_roots(monkeypatch):
    def fail() -> list[TemplateRoot]:
        raise AssertionError("template roots should not be scanned")

    monkeypatch.setattr(bridge, "template_roots", fail)
    bridge.check_effects(_document())


def test_missing_final_cut_is_a_dependency_error(monkeypatch):
    monkeypatch.setattr(bridge, "find_final_cut_pro", lambda: None)
    with pytest.raises(FCPMCPError) as caught:
        bridge.interchange_resources()
    assert caught.value.code is ErrorCode.DEPENDENCY_MISSING


def test_bridge_programs_address_final_cut_by_discovered_bundle_id():
    for program in (bridge.OPEN_DOCUMENT, bridge.INSPECT_LIBRARIES):
        assert program.targets_final_cut is True
        assert "com.apple.FinalCut" not in program.source
        assert 'Application("Final Cut Pro")' not in program.source
        assert 'tell application "Final Cut Pro"' not in program.source


def test_library_paths_compare_across_unicode_normalization():
    nfc = "/Users/example/Movies/Sem Título.fcpbundle"
    nfd = "/Users/example/Movies/Sem Título.fcpbundle"
    assert nfc != nfd
    assert bridge.same_path(Path(nfc), nfd)
    assert not bridge.same_path(nfc, "/Users/example/Movies/Sem Titulo.fcpbundle")
