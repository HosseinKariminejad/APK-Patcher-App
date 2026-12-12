"""External tool discovery and non-blocking subprocess execution."""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

LogFn = Callable[[str], None]


class ToolError(RuntimeError):
    """A required tool is missing or an external command failed."""


class CancelledError(RuntimeError):
    """The user cancelled a running operation."""


@dataclass(frozen=True)
class ToolSpec:
    key: str                     # internal id, e.g. "apktool"
    executable: str              # binary name searched on PATH
    env_var: str                 # env var that may hold an explicit full path
    install_hint: str
    in_build_tools: bool = False # also search $ANDROID_HOME/build-tools/*


TOOL_SPECS: dict[str, ToolSpec] = {
    "java": ToolSpec("java", "java", "JAVA_PATH",
                     "Install a JDK 17+ and add it to PATH, or set JAVA_HOME."),
    "keytool": ToolSpec("keytool", "keytool", "KEYTOOL_PATH",
                        "Keytool ships with the JDK; make sure its bin directory is on PATH."),
    "apktool": ToolSpec("apktool", "apktool", "APKTOOL_PATH",
                        "Download apktool from https://apktool.org and put its wrapper on PATH."),
    "zipalign": ToolSpec("zipalign", "zipalign", "ZIPALIGN_PATH",
                         "Install Android SDK Build-Tools (sdkmanager 'build-tools;35.0.0').", True),
    "apksigner": ToolSpec("apksigner", "apksigner", "APKSIGNER_PATH",
                          "apksigner is part of Android SDK Build-Tools, next to zipalign.", True),
}


def _exe_names(name: str) -> list[str]:
    """Windows wrappers may be .exe, .bat or .cmd."""
    if os.name == "nt":
        return [name + ext for ext in (".exe", ".bat", ".cmd", "")]
    return [name]


def _version_key(path: str) -> list[int]:
    return [int(p) if p.isdigit() else 0
            for p in re.split(r"[.\-]", os.path.basename(path))]


def _search_build_tools(exe: str) -> Optional[str]:
    """Look in the newest Android SDK build-tools directory first."""
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env)
        if not root:
            continue
        versions = sorted(glob.glob(os.path.join(root, "build-tools", "*")),
                          key=_version_key, reverse=True)
        for version_dir in versions:
            for name in _exe_names(exe):
                candidate = os.path.join(version_dir, name)
                if os.path.isfile(candidate):
                    return candidate
    return None


def locate(spec: ToolSpec) -> Optional[str]:
    """Resolve a tool to an absolute path, or None if it cannot be found."""
    override = os.environ.get(spec.env_var)
    if override and os.path.isfile(override):
        return override
    if spec.key in ("java", "keytool") and os.environ.get("JAVA_HOME"):
        for name in _exe_names(spec.executable):
            candidate = Path(os.environ["JAVA_HOME"]) / "bin" / name
            if candidate.is_file():
                return str(candidate)
    found = shutil.which(spec.executable)
    if found:
        return found
    return _search_build_tools(spec.executable) if spec.in_build_tools else None


def require(key: str) -> str:
    """Return the tool's path or raise ToolError with an actionable message."""
    spec = TOOL_SPECS[key]
    path = locate(spec)
    if path is None:
        raise ToolError(f"'{spec.executable}' not found. {spec.install_hint} "
                        f"(or set {spec.env_var} to its full path).")
    return path


def _quote(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg


class ToolRunner:
    """Runs external tools, streaming merged stdout/stderr line by line to `log`.

    Designed to run inside a worker thread. Cancellation is cooperative: the
    cancel event is checked between output lines and the process is terminated.
    """

    def __init__(self, log: LogFn, cancel_event: threading.Event) -> None:
        self._log = log
        self._cancel = cancel_event
        self._paths: dict[str, str] = {}

    def path(self, key: str) -> str:
        if key not in self._paths:
            self._paths[key] = require(key)
        return self._paths[key]

    def run(self, key: str, args: Sequence[object], *, cwd: Optional[Path] = None,
            env: Optional[dict[str, str]] = None, check: bool = True) -> int:
        cmd = [self.path(key), *map(str, args)]
        self._log("$ " + " ".join(_quote(c) for c in cmd))
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env={**os.environ, **(env or {})},
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except OSError as exc:
            raise ToolError(f"Could not start {cmd[0]}: {exc}") from exc

        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if self._cancel.is_set():
                    raise CancelledError("Cancelled by user.")
                self._log(line.rstrip())
        except CancelledError:
            proc.terminate()
            proc.wait()
            raise

        rc = proc.wait()
        if check and rc != 0:
            raise ToolError(f"{key} exited with code {rc}. See the log above.")
        return rc


def probe_version(path: str, args: list[str]) -> str:
    """Best-effort version string; never raises."""
    try:
        proc = subprocess.run([path, *args], capture_output=True, text=True,
                              timeout=20, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        if line.strip():
            return line.strip()
    return "unknown"


def tool_report() -> list[tuple[str, Optional[str], str]]:
    """(key, resolved path or None, version) for every known tool."""
    rows: list[tuple[str, Optional[str], str]] = []
    for key, spec in TOOL_SPECS.items():
        path = locate(spec)
        version = ""
        if path:
            version = probe_version(path, ["-version"] if key == "java" else ["--version"])
        rows.append((key, path, version))
    return rows