"""Patch-module interface, compatibility model and the generic rule engine.

Concrete modules only declare what they are and which target kinds they
understand. All file manipulation lives here, so every module gets the same
safety behaviour: rules must match an exact expected count, binary edits
verify the original bytes first, and dry runs never write.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import ClassVar, Optional

from ..inspector import ApkStructure
from ..tools import LogFn
from .profile import ModuleRules, PatchProfile


class TargetType(str, Enum):
    """Kinds of artefact a module may touch."""
    SMALI = "smali"
    MANIFEST = "manifest"
    BINARY_OFFSET_PROFILE = "binary_offset_profile"
    FRIDA_SCRIPT = "frida_script"


class CompatStatus(str, Enum):
    READY = "READY"
    NEEDS_PROFILE = "NEEDS PROFILE"


class PatchOutcome(str, Enum):
    APPLIED = "APPLIED"
    PARTIAL = "PARTIAL"   # some rules applied, some failed
    SKIPPED = "SKIPPED"   # nothing to do or prerequisites missing
    FAILED = "FAILED"     # rules existed but none matched


@dataclass
class CompatReport:
    status: CompatStatus
    messages: list[str] = field(default_factory=list)


@dataclass
class PatchContext:
    work_dir: Path                  # decompiled apktool tree
    apk: ApkStructure
    package_name: Optional[str]
    profile: Optional[PatchProfile]
    log: LogFn
    dry_run: bool = False


@dataclass
class PatchResult:
    module_key: str
    outcome: PatchOutcome = PatchOutcome.SKIPPED
    applied: int = 0
    failed: int = 0
    companion_files: list[Path] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)


def _outcome(applied: int, failed: int) -> PatchOutcome:
    if failed == 0:
        return PatchOutcome.APPLIED if applied else PatchOutcome.SKIPPED
    return PatchOutcome.PARTIAL if applied else PatchOutcome.FAILED


def _fail(ctx: PatchContext, result: PatchResult, message: str) -> None:
    result.failed += 1
    ctx.log(f"  [FAIL] {message}")


class PatchModule:
    """Base class for patch modules.

    Subclasses declare class attributes; the shared `apply` implements the
    workflow: precheck -> hints -> text rules -> binary rules -> companions.
    """

    key: ClassVar[str]
    label: ClassVar[str]
    description: ClassVar[str]
    supported_targets: ClassVar[frozenset[TargetType]]
    requires_profile: ClassVar[bool] = True   # False would mean hint-only is acceptable
    hint_keywords: ClassVar[tuple[str, ...]] = ()
    limitations: ClassVar[str] = ""

    # ----- compatibility -------------------------------------------------

    def allowed_kinds(self) -> set[str]:
        return {t.value for t in self.supported_targets}

    def precheck(self, profile: Optional[PatchProfile]) -> CompatReport:
        """Static check using only the profile. Does not need the decompiled APK."""
        rules: Optional[ModuleRules] = profile.rules_for(self.key) if profile else None
        if rules is None or rules.is_empty():
            if self.requires_profile:
                return CompatReport(CompatStatus.NEEDS_PROFILE, [
                    f"No '{self.key}' rules in the selected profile. Module will be skipped."])
            return CompatReport(CompatStatus.READY, ["Hint-only: no rules configured."])

        messages: list[str] = []
        declared = rules.target_kinds()
        usable = declared & self.allowed_kinds()
        ignored = declared - usable
        if ignored:
            messages.append(f"Ignoring target(s) this module does not support: {', '.join(sorted(ignored))}.")
        if not usable:
            return CompatReport(CompatStatus.NEEDS_PROFILE,
                                messages + ["No profile rules use a target this module supports."])
        if self.limitations:
            messages.append(f"Limitation: {self.limitations}")
        return CompatReport(CompatStatus.READY, messages)

    # ----- execution -----------------------------------------------------

    def apply(self, ctx: PatchContext) -> PatchResult:
        result = PatchResult(self.key)
        report = self.precheck(ctx.profile)
        for msg in report.messages:
            ctx.log(f"  [{self.key}] {msg}")
        if report.status is not CompatStatus.READY:
            result.messages = report.messages
            return result

        self._log_hints(ctx)
        rules = ctx.profile.rules_for(self.key) if ctx.profile else None
        if rules is None:  # hint-only module
            return result

        self._run_text_rules(ctx, rules, result)
        self._run_binary_rules(ctx, rules, result)
        self._collect_companions(ctx, rules, result)
        result.outcome = _outcome(result.applied, result.failed)
        return result

    def _log_hints(self, ctx: PatchContext) -> None:
        """Heuristic only: filename keyword matches help the profile author."""
        if not self.hint_keywords:
            return
        hits: list[str] = []
        for path in ctx.work_dir.rglob("*.smali"):
            rel = path.relative_to(ctx.work_dir).as_posix()
            if any(k in rel.lower() for k in self.hint_keywords):
                hits.append(rel)
                if len(hits) >= 10:
                    break
        if hits:
            ctx.log(f"  [HINT] candidate smali files by name: {', '.join(hits)}")
        else:
            ctx.log("  [HINT] no smali filenames match this module's keywords; "
                    "rules may need manual discovery.")

    def _run_text_rules(self, ctx: PatchContext, rules: ModuleRules, result: PatchResult) -> None:
        allowed = self.allowed_kinds()
        for rule in rules.text_rules:
            if rule.kind not in allowed:
                continue
            # Collect every change first, so a count mismatch writes nothing.
            pending: list[tuple[Path, bytes, int]] = []
            for path in sorted(ctx.work_dir.glob(rule.file_glob)):
                if not path.is_file():
                    continue
                # Work on bytes so CRLF line endings survive the round trip.
                text = path.read_bytes().decode("utf-8", errors="surrogateescape")
                new_text, count = rule.pattern.subn(rule.replacement, text)
                if count:
                    pending.append((path, new_text.encode("utf-8", errors="surrogateescape"), count))

            total = sum(count for _, _, count in pending)
            if total != rule.expected_matches:
                _fail(ctx, result, f"{rule.description}: expected {rule.expected_matches} "
                                   f"match(es) in {rule.file_glob}, found {total}. Not applied.")
                continue
            if not ctx.dry_run:
                for path, data, _ in pending:
                    path.write_bytes(data)
            result.applied += 1
            suffix = " (dry run)" if ctx.dry_run else ""
            ctx.log(f"  [OK] {rule.description}: {total} replacement(s) in {len(pending)} file(s){suffix}")

    def _run_binary_rules(self, ctx: PatchContext, rules: ModuleRules, result: PatchResult) -> None:
        if "binary_offset_profile" not in self.allowed_kinds():
            return
        root = ctx.work_dir.resolve()
        for rule in rules.binary_rules:
            target = (ctx.work_dir / rule.file).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                _fail(ctx, result, f"{rule.description}: {rule.file} not found in workspace.")
                continue
            data = bytearray(target.read_bytes())
            end = rule.offset + len(rule.expect)
            if end > len(data):
                _fail(ctx, result, f"{rule.description}: offset 0x{rule.offset:X} is outside the file.")
                continue
            current = bytes(data[rule.offset:end])
            if current != rule.expect:
                _fail(ctx, result, f"{rule.description}: bytes at 0x{rule.offset:X} are "
                                   f"{current.hex()}, expected {rule.expect.hex()}. "
                                   "This profile does not match this build; not applied.")
                continue
            if not ctx.dry_run:
                data[rule.offset:end] = rule.replace
                target.write_bytes(bytes(data))
            result.applied += 1
            suffix = " (dry run)" if ctx.dry_run else ""
            ctx.log(f"  [OK] {rule.description}: patched 0x{rule.offset:X} in {rule.file}{suffix}")

    def _collect_companions(self, ctx: PatchContext, rules: ModuleRules, result: PatchResult) -> None:
        """Frida scripts cannot be injected into an APK; they are exported beside it."""
        if "frida_script" not in self.allowed_kinds():
            return
        for script in rules.frida_scripts:
            if script.is_file():
                result.companion_files.append(script)
                ctx.log(f"  [INFO] Frida script exported as companion (not injected): {script.name}")
            else:
                _fail(ctx, result, f"Frida script missing: {script}")