"""End-to-end orchestration: inspect -> decompile -> patch -> rebuild -> align -> sign.

Runs in a worker thread. It never touches Tk widgets; it only calls the `log`
callback, which the GUI routes through a thread-safe queue.
"""
from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .inspector import InspectionError, inspect_apk
from .patches.base import PatchContext, PatchOutcome, PatchResult
from .patches.modules import MODULES_BY_KEY
from .patches.profile import ProfileError, load_profile
from .signing import KeystoreConfig, sign_apk, verify_apk, zipalign
from .tools import CancelledError, LogFn, ToolError, ToolRunner


@dataclass
class PipelineOptions:
    input_apk: Path
    output_apk: Path
    module_keys: list[str]
    profile_path: Optional[Path] = None
    keystore: Optional[KeystoreConfig] = None
    use_zipalign: bool = True
    zipalign_page_kb: int = 4          # 16 for 16 KB page-size compatibility
    dry_run: bool = False              # patch report only; no rebuild or signing
    strict: bool = False               # abort before rebuild unless every module APPLIED
    keep_workspace: bool = False
    workspace_root: Optional[Path] = None


@dataclass
class PipelineResult:
    success: bool
    output_apk: Optional[Path] = None
    workspace: Optional[Path] = None   # set only if the workspace was kept
    module_results: list[PatchResult] = field(default_factory=list)


def read_package_name(manifest: Path) -> Optional[str]:
    try:
        return ET.parse(manifest).getroot().get("package")
    except (OSError, ET.ParseError):
        return None


def _remove_tree(path: Path) -> None:
    """Remove a tree, clearing read-only flags (common on Windows)."""
    def _retry(func, failed_path, _exc):
        os.chmod(failed_path, stat.S_IWRITE)
        func(failed_path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_retry)
    else:
        shutil.rmtree(path, onerror=_retry)


class PatchPipeline:
    def __init__(self, options: PipelineOptions, log: LogFn, cancel_event) -> None:
        self.opts = options
        self._log = log
        self._cancel = cancel_event

    # ----- helpers --------------------------------------------------------

    def _required_tools(self) -> list[str]:
        tools = ["java", "apktool"]
        if not self.opts.dry_run:
            tools.append("apksigner")
            if self.opts.use_zipalign:
                tools.append("zipalign")
        return tools

    def _preflight(self, runner: ToolRunner) -> None:
        o = self.opts
        if not o.input_apk.is_file():
            raise ValueError(f"Input APK not found: {o.input_apk}")
        if not o.output_apk.parent.is_dir():
            raise ValueError(f"Output folder does not exist: {o.output_apk.parent}")
        if not o.dry_run:
            if o.keystore is None:
                raise ValueError("No keystore configured.")
            o.keystore.validate()

        missing: list[str] = []
        for key in self._required_tools():
            try:
                runner.path(key)
            except ToolError as exc:
                missing.append(str(exc))
        if missing:
            raise ToolError("Missing required tools:\n  - " + "\n  - ".join(missing))
        self._log("Preflight OK: all required tools found.")

    def _load_profile(self, package: Optional[str]):
        if self.opts.profile_path is None:
            self._log("No profile selected: profile-dependent modules will be skipped.")
            return None
        profile = load_profile(self.opts.profile_path)
        self._log(f"Profile: {profile.game_name} (package {profile.package or 'unspecified'})")
        if profile.package and package and profile.package != package:
            self._log(f"WARNING: profile targets {profile.package} but the APK is {package}. "
                      "Rules will probably not match.")
        return profile

    def _summarise(self, results: list[PatchResult]) -> None:
        self._log("== Patch summary ==")
        for r in results:
            self._log(f"  {r.module_key:<22} {r.outcome.value:<8} applied={r.applied} failed={r.failed}")

    def _export_companions(self, results: list[PatchResult], output: Path) -> None:
        files = [f for r in results for f in r.companion_files]
        if not files:
            return
        dest = output.with_name(output.stem + "_companion")
        dest.mkdir(exist_ok=True)
        for f in files:
            shutil.copy2(f, dest / f.name)
        self._log(f"Companion files (not injected into the APK) written to {dest}")

    # ----- main entry -----------------------------------------------------

    def run(self) -> PipelineResult:
        o, log = self.opts, self._log
        runner = ToolRunner(log, self._cancel)
        workspace = Path(tempfile.mkdtemp(
            prefix="apkpatch_", dir=str(o.workspace_root) if o.workspace_root else None))
        log(f"Workspace: {workspace}")

        results: list[PatchResult] = []
        success = False
        try:
            self._preflight(runner)

            info = inspect_apk(o.input_apk)
            log(f"Structure: {info.summary()}")

            decoded = workspace / "decoded"
            unsigned = workspace / "unsigned.apk"
            aligned = workspace / "aligned.apk"

            log("== Decompile ==")
            runner.run("apktool", ["d", "-f", o.input_apk, "-o", decoded])

            package = read_package_name(decoded / "AndroidManifest.xml")
            log(f"Package: {package or 'unknown'}")
            profile = self._load_profile(package)

            log("== Apply patch modules ==")
            ctx = PatchContext(work_dir=decoded, apk=info, package_name=package,
                               profile=profile, log=log, dry_run=o.dry_run)
            for key in o.module_keys:
                module = MODULES_BY_KEY[key]
                log(f"-- {module.label}")
                results.append(module.apply(ctx))
            self._summarise(results)

            if o.strict and any(r.outcome is not PatchOutcome.APPLIED for r in results):
                raise ValueError("Strict mode: not every selected module applied cleanly. "
                                 "Aborting before rebuild.")

            if o.dry_run:
                log("Dry run complete: nothing was rebuilt or signed.")
            else:
                log("== Rebuild ==")
                runner.run("apktool", ["b", decoded, "-o", unsigned])

                signing_input = unsigned
                if o.use_zipalign:
                    log("== Align ==")
                    zipalign(runner, unsigned, aligned, o.zipalign_page_kb)
                    signing_input = aligned

                log("== Sign ==")
                assert o.keystore is not None
                sign_apk(runner, signing_input, o.output_apk, o.keystore)

                log("== Verify ==")
                verify_apk(runner, o.output_apk)
                self._export_companions(results, o.output_apk)
                log(f"Done: {o.output_apk}")
            success = True

        except CancelledError as exc:
            log(f"Cancelled: {exc}")
        except (ToolError, ValueError, InspectionError, ProfileError) as exc:
            log(f"ERROR: {exc}")
        finally:
            # Failed runs keep the workspace so the decompiled tree can be inspected.
            keep = o.keep_workspace or not success
            if keep:
                log(f"Workspace kept for inspection: {workspace}")
            else:
                try:
                    _remove_tree(workspace)
                    log("Temporary workspace removed.")
                except OSError as exc:
                    log(f"Could not fully remove {workspace}: {exc}")

        return PipelineResult(
            success=success,
            output_apk=o.output_apk if success and not o.dry_run else None,
            workspace=workspace if keep else None,
            module_results=results,
        )