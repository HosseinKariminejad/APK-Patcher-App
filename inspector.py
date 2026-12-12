"""Zip-level structure detection. Reads the central directory only; no extraction."""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

_DEX_RE = re.compile(r"classes\d*\.dex")


class InspectionError(ValueError):
    """The file is not a readable APK/zip archive."""


@dataclass
class ApkStructure:
    path: Path
    entry_count: int
    dex_files: list[str] = field(default_factory=list)
    native_abis: list[str] = field(default_factory=list)
    has_manifest: bool = False
    has_il2cpp: bool = False
    has_mono: bool = False
    has_unreal: bool = False

    @property
    def engine_guess(self) -> str:
        # IL2CPP builds may also ship Managed/*.dll stubs, so check IL2CPP first.
        if self.has_il2cpp:
            return "Unity IL2CPP"
        if self.has_mono:
            return "Unity Mono"
        if self.has_unreal:
            return "Unreal Engine"
        if self.dex_files:
            return "Dalvik/Smali (native Android)"
        return "Unknown"

    def summary(self) -> str:
        abis = ", ".join(self.native_abis) or "none"
        return (f"{self.engine_guess} | {len(self.dex_files)} dex | "
                f"ABIs: {abis} | {self.entry_count} entries")


def inspect_apk(path: Path) -> ApkStructure:
    if not path.is_file():
        raise InspectionError(f"Not a file: {path}")
    if not zipfile.is_zipfile(path):
        raise InspectionError(f"{path.name} is not a valid APK (zip) archive.")

    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()

    abis = sorted({n.split("/")[1] for n in names
                   if n.startswith("lib/") and n.count("/") >= 2})
    return ApkStructure(
        path=path,
        entry_count=len(names),
        dex_files=sorted(n for n in names if _DEX_RE.fullmatch(n)),
        native_abis=abis,
        has_manifest="AndroidManifest.xml" in names,
        has_il2cpp=any(n.startswith("lib/") and n.endswith("/libil2cpp.so") for n in names),
        has_mono=any(n.startswith("assets/bin/Data/Managed/") and n.endswith(".dll") for n in names),
        has_unreal=any(n.startswith("lib/") and ("libUE4" in n or "libUnreal" in n) for n in names),
    )