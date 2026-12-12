"""Patch profile loading and validation.

A profile is a JSON file describing *one specific build* of a game. Each
module gets a section with rule lists:

  "smali":                 regex edits to files matched by a glob
  "manifest":              regex edits to AndroidManifest.xml
  "binary_offset_profile": verified byte patches at a file offset
  "frida_script":          companion scripts exported next to the APK
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

SUPPORTED_SCHEMA = 1
_DEFAULT_GLOBS = {"smali": "smali*/**/*.smali", "manifest": "AndroidManifest.xml"}
_GROUP_REF = re.compile(r"\\(\d+)")


class ProfileError(ValueError):
    """The profile file is unreadable or malformed."""


@dataclass(frozen=True)
class TextRule:
    kind: str                 # "smali" or "manifest"
    description: str
    file_glob: str            # relative to the decompiled workspace
    pattern: re.Pattern[str]
    replacement: str
    expected_matches: int = 1 # safety: the rule must match exactly this often


@dataclass(frozen=True)
class BinaryRule:
    description: str
    file: str                 # relative to the decompiled workspace
    offset: int
    expect: bytes             # original bytes; must match before patching
    replace: bytes            # same length as `expect`


@dataclass
class ModuleRules:
    text_rules: list[TextRule] = field(default_factory=list)
    binary_rules: list[BinaryRule] = field(default_factory=list)
    frida_scripts: list[Path] = field(default_factory=list)
    notes: str = ""

    def is_empty(self) -> bool:
        return not (self.text_rules or self.binary_rules or self.frida_scripts)

    def target_kinds(self) -> set[str]:
        kinds = {r.kind for r in self.text_rules}
        if self.binary_rules:
            kinds.add("binary_offset_profile")
        if self.frida_scripts:
            kinds.add("frida_script")
        return kinds


@dataclass
class PatchProfile:
    path: Path
    game_name: str
    package: Optional[str]
    modules: dict[str, ModuleRules]

    def rules_for(self, module_key: str) -> Optional[ModuleRules]:
        return self.modules.get(module_key)


def _as_list(section: dict[str, Any], key: str) -> list[Any]:
    value = section.get(key, [])
    if not isinstance(value, list):
        raise ProfileError(f"'{key}' must be a list")
    return value


def _parse_text_rule(kind: str, raw: Any) -> TextRule:
    if not isinstance(raw, dict):
        raise ProfileError(f"{kind} rule must be an object")
    pattern_src, replacement = raw.get("pattern"), raw.get("replace")
    if not isinstance(pattern_src, str) or not isinstance(replacement, str):
        raise ProfileError(f"{kind} rule needs string 'pattern' and 'replace'")
    try:
        pattern = re.compile(pattern_src, re.MULTILINE)
    except re.error as exc:
        raise ProfileError(f"invalid regex {pattern_src!r}: {exc}") from exc
    # Reject back-references to groups that don't exist before touching any file.
    max_group = max((int(g) for g in _GROUP_REF.findall(replacement)), default=0)
    if max_group > pattern.groups:
        raise ProfileError(f"replacement references group \\{max_group} but pattern has {pattern.groups}")
    expected = raw.get("expected_matches", 1)
    if not isinstance(expected, int) or expected < 1:
        raise ProfileError("'expected_matches' must be an integer >= 1")
    return TextRule(
        kind=kind,
        description=str(raw.get("description", pattern_src[:50])),
        file_glob=str(raw.get("file", _DEFAULT_GLOBS[kind])),
        pattern=pattern,
        replacement=replacement,
        expected_matches=expected,
    )


def _parse_binary_rule(raw: Any) -> BinaryRule:
    if not isinstance(raw, dict):
        raise ProfileError("binary rule must be an object")
    try:
        offset_raw = raw["offset"]
        offset = int(offset_raw, 0) if isinstance(offset_raw, str) else int(offset_raw)
        expect = bytes.fromhex(raw["expect_hex"])
        replace = bytes.fromhex(raw["replace_hex"])
        file = str(raw["file"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ProfileError(f"invalid binary rule: {exc}") from exc
    if not expect or len(expect) != len(replace):
        raise ProfileError("'expect_hex' and 'replace_hex' must be non-empty and the same length")
    if offset < 0:
        raise ProfileError("offset must be >= 0")
    return BinaryRule(str(raw.get("description", f"{file}@{offset:#x}")), file, offset, expect, replace)


def load_profile(path: Path) -> PatchProfile:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"Cannot read profile {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProfileError("Profile root must be a JSON object")
    if data.get("schema_version") != SUPPORTED_SCHEMA:
        raise ProfileError(f"Unsupported schema_version (expected {SUPPORTED_SCHEMA})")

    modules: dict[str, ModuleRules] = {}
    for key, section in data.get("modules", {}).items():
        if not isinstance(section, dict):
            raise ProfileError(f"Module section '{key}' must be an object")
        rules = ModuleRules(notes=str(section.get("notes", "")))
        for raw in _as_list(section, "smali"):
            rules.text_rules.append(_parse_text_rule("smali", raw))
        for raw in _as_list(section, "manifest"):
            rules.text_rules.append(_parse_text_rule("manifest", raw))
        for raw in _as_list(section, "binary_offset_profile"):
            rules.binary_rules.append(_parse_binary_rule(raw))
        for script in _as_list(section, "frida_script"):
            rules.frida_scripts.append((path.parent / str(script)).resolve())
        modules[key] = rules

    return PatchProfile(
        path=path,
        game_name=str(data.get("game_name", "unnamed profile")),
        package=data.get("package"),
        modules=modules,
    )