"""PySide6 front end: dark, rounded and scrollable.

Long-running work runs on a worker thread. The worker only emits Qt signals;
Qt delivers them to the GUI thread, so widgets are never touched off-thread.
"""
from __future__ import annotations

import sys
import threading
import traceback
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from . import DISCLAIMER, __version__
from .inspector import InspectionError, inspect_apk
from .patches.base import CompatStatus
from .patches.modules import ALL_MODULES
from .patches.profile import PatchProfile, ProfileError, load_profile
from .pipeline import PatchPipeline, PipelineOptions, PipelineResult
from .signing import DEBUG_KEYSTORE, KeystoreConfig, generate_keystore
from .tools import TOOL_SPECS, LogFn, ToolRunner, tool_report
from .ui_kit import (
    ACCENT, ACCENT_2, DANGER, INFO, MUTED, SUCCESS, WARNING,
    Card, Chip, LogView, PulseBar, Segmented, StepBar, SwitchRow, ToggleSwitch,
    caption, stylesheet, ui_family,
)

STAGES = ("Inspect", "Decompile", "Patch", "Rebuild", "Sign")
_STAGE_MARKERS = (
    ("Preflight", 0), ("== Decompile", 1), ("== Apply", 2),
    ("== Rebuild", 3), ("== Align", 4), ("== Sign", 4), ("== Verify", 4),
)
STATUS_COLOR = {CompatStatus.READY: SUCCESS, CompatStatus.NEEDS_PROFILE: WARNING}


def stage_for(line: str) -> Optional[int]:
    """Map a pipeline log line to a stepper index, if it marks a stage."""
    for marker, index in _STAGE_MARKERS:
        if marker in line:
            return index
    return None


class _Bridge(QObject):
    """Carries worker-thread events to the GUI thread via queued signals."""

    log_line = Signal(str)
    task_done = Signal(str, object, str)   # (task name, result, traceback or "")


class App(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"APK Patch Orchestrator  ·  v{__version__}")
        self.resize(1280, 940)
        self.setMinimumSize(1160, 860)

        self._bridge = _Bridge(self)
        self._bridge.log_line.connect(self._append_log)
        self._bridge.task_done.connect(self._on_task_done)

        self._cancel = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._profile: Optional[PatchProfile] = None
        self._stage = -1
        self._busy_widgets: list[QPushButton] = []
        self._ks_edits: list[QLineEdit] = []
        self._module_switches: dict[str, ToggleSwitch] = {}
        self._module_widgets: dict[str, tuple[Chip, QLabel]] = {}

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(28, 20, 28, 20)
        outer.setSpacing(12)

        outer.addLayout(self._build_header())
        outer.addWidget(self._build_banner())
        outer.addWidget(self._build_stepper())
        outer.addWidget(self._build_main(), 1)     # takes all remaining height
        outer.addWidget(self._build_log())
        outer.addLayout(self._build_actions())

        self.input_edit.textChanged.connect(self._on_input_changed)
        QShortcut(QKeySequence("Ctrl+O"), self).activated.connect(self._browse_input)
        self._refresh_compat()

    # ------------------------------------------------------------ header & banner

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("APK Patch Orchestrator")
        title.setObjectName("title")
        subtitle = QLabel("Decompile  ·  Patch  ·  Rebuild  ·  Sign")
        subtitle.setObjectName("muted")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        row.addLayout(titles)
        row.addStretch(1)

        row.addWidget(Chip(f"v{__version__}", ACCENT))
        check = QPushButton("Check tools")
        check.setMinimumHeight(38)
        check.clicked.connect(self._on_check_tools)
        self._busy_widgets.append(check)
        row.addWidget(check)
        return row

    def _build_banner(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("warn")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(16, 10, 16, 10)
        text = QLabel("⚠  " + DISCLAIMER)
        text.setObjectName("warnText")
        text.setWordWrap(True)
        lay.addWidget(text)
        return frame

    def _build_stepper(self) -> Card:
        card = Card(kind="card", margin=14)
        self.steps = StepBar(STAGES)
        card.vbox.addWidget(self.steps)
        return card

    # ------------------------------------------------------------ bottom bar

    def _build_log(self) -> LogView:
        self.console = LogView()
        return self.console

    def _build_actions(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        self._export_btn = QPushButton("Export APK")
        self._export_btn.setObjectName("primary")
        self._export_btn.setMinimumHeight(44)
        self._export_btn.clicked.connect(self._on_export)

        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.setObjectName("danger")
        self._cancel_btn.setMinimumHeight(44)
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.clicked.connect(self._on_cancel)

        save = QPushButton("Save log")
        save.setMinimumHeight(44)
        save.clicked.connect(self._save_log)
        clear = QPushButton("Clear log")
        clear.setMinimumHeight(44)
        clear.clicked.connect(self.console.clear)

        for btn in (self._export_btn, self._cancel_btn, save, clear):
            row.addWidget(btn)
        row.addStretch(1)
        self._busy_widgets.extend([self._export_btn, save, clear])

        self._status = QLabel("Ready")
        self._status.setObjectName("status")
        self._pulse = PulseBar(180)
        row.addWidget(self._status)
        row.addSpacing(14)
        row.addWidget(self._pulse)
        return row

    # ------------------------------------------------------------ scrollable main area

    def _build_main(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget(objectName="page")
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 0, 10, 0)
        grid.setHorizontalSpacing(14)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        grid.addLayout(left, 0, 0)
        grid.addLayout(right, 0, 1)

        left.addWidget(self._build_input_card())
        left.addWidget(self._build_signing_card())
        left.addStretch(1)
        right.addWidget(self._build_modules_card())
        right.addWidget(self._build_options_card())
        right.addStretch(1)

        scroll.setWidget(page)
        return scroll

    def _field(self, layout: QVBoxLayout, text: str, edit: QLineEdit,
               buttons: list[tuple[str, Callable[[], None]]]) -> None:
        """Caption, text field and action buttons on one row."""
        layout.addWidget(caption(text))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(edit, 1)
        for label_text, slot in buttons:
            btn = QPushButton(label_text)
            btn.setMinimumHeight(36)
            btn.clicked.connect(slot)
            row.addWidget(btn)
            self._busy_widgets.append(btn)
        layout.addLayout(row)

    def _build_input_card(self) -> Card:
        card = Card("Input", "APK file and output")
        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText("Choose a .apk file…")
        self.output_edit = QLineEdit()
        self.profile_edit = QLineEdit()
        self.profile_edit.setReadOnly(True)
        self.profile_edit.setPlaceholderText("No profile selected")

        self._field(card.vbox, "Input APK", self.input_edit,
                    [("Browse", self._browse_input)])
        self._field(card.vbox, "Output APK", self.output_edit,
                    [("Browse", self._browse_output)])
        self._field(card.vbox, "Patch profile (optional)", self.profile_edit,
                    [("Choose", self._browse_profile), ("Clear", self._clear_profile)])

        info = QHBoxLayout()
        info.setSpacing(12)
        self.engine_chip = Chip("No APK loaded", MUTED)
        self.apk_summary = QLabel("")
        self.apk_summary.setObjectName("mono")
        info.addWidget(self.engine_chip)
        info.addWidget(self.apk_summary, 1)
        card.vbox.addSpacing(8)
        card.vbox.addLayout(info)
        return card

    def _build_signing_card(self) -> Card:
        card = Card("Signing", "Keystore for the final APK")
        self.keystore_edit = QLineEdit(str(Path.home() / ".apkpatch" / "test.keystore"))
        self._field(card.vbox, "Keystore", self.keystore_edit,
                    [("Browse", self._browse_keystore), ("Generate", self._on_generate)])

        self.alias_edit = QLineEdit("patchkey")
        self.store_pw_edit = QLineEdit()
        self.store_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_pw_edit = QLineEdit()
        self.key_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        for col, (text, edit) in enumerate((("Alias", self.alias_edit),
                                            ("Store password", self.store_pw_edit),
                                            ("Key password", self.key_pw_edit))):
            box = QVBoxLayout()
            box.setSpacing(4)
            box.addWidget(caption(text))
            box.addWidget(edit)
            grid.addLayout(box, 0, col)
            grid.setColumnStretch(col, 1)
        card.vbox.addSpacing(6)
        card.vbox.addLayout(grid)

        self._ks_edits.extend([self.keystore_edit, self.alias_edit,
                               self.store_pw_edit, self.key_pw_edit])
        self.debug_ks = SwitchRow("Use Android debug keystore (test builds only)")
        self.debug_ks.toggled.connect(self._on_debug_toggle)
        card.vbox.addSpacing(10)
        card.vbox.addWidget(self.debug_ks)
        return card

    def _build_modules_card(self) -> Card:
        card = Card("Patch modules", "Enable what you need")
        for module in ALL_MODULES:
            row = Card(kind="row", margin=14)

            top = QHBoxLayout()
            top.setSpacing(10)
            switch = ToggleSwitch(False)
            self._module_switches[module.key] = switch
            title = QLabel(module.label)
            title.setObjectName("modTitle")
            chip = Chip("", MUTED)
            top.addWidget(switch)
            top.addWidget(title)
            top.addStretch(1)
            top.addWidget(chip)

            detail = QLabel("")
            detail.setObjectName("detail")
            detail.setWordWrap(True)

            row.vbox.addLayout(top)
            row.vbox.addWidget(detail)
            card.vbox.addWidget(row)
            self._module_widgets[module.key] = (chip, detail)
        return card

    def _build_options_card(self) -> Card:
        card = Card("Options")
        self.zipalign_sw = SwitchRow("Zipalign before signing", True)
        self.keep_sw = SwitchRow("Keep workspace")
        self.dry_sw = SwitchRow("Dry run (report only)")
        self.strict_sw = SwitchRow("Strict (all modules must apply)")

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        for i, widget in enumerate((self.zipalign_sw, self.keep_sw,
                                    self.dry_sw, self.strict_sw)):
            grid.addWidget(widget, i // 2, i % 2)
        card.vbox.addLayout(grid)

        seg_row = QHBoxLayout()
        seg_row.setSpacing(12)
        seg_row.addWidget(caption("Page size"))
        self.page_seg = Segmented((("4", "4 KB · standard"),
                                   ("16", "16 KB · Android 15+")), "4")
        seg_row.addWidget(self.page_seg)
        seg_row.addStretch(1)
        card.vbox.addSpacing(8)
        card.vbox.addLayout(seg_row)

        self.workdir_edit = QLineEdit()
        self.workdir_edit.setPlaceholderText("Empty = system temp folder")
        card.vbox.addSpacing(8)
        self._field(card.vbox, "Work directory", self.workdir_edit,
                    [("Browse", self._browse_workdir)])
        return card

    # ------------------------------------------------------------ input handling

    def _browse_input(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select APK", "", "Android packages (*.apk);;All files (*)")
        if path:
            self.input_edit.setText(path)

    def _browse_output(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Output APK", "", "Android packages (*.apk)")
        if path:
            self.output_edit.setText(path)

    def _browse_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select patch profile", "", "JSON profile (*.json);;All files (*)")
        if path:
            self.profile_edit.setText(path)
            self._load_profile()

    def _clear_profile(self) -> None:
        self.profile_edit.clear()
        self._load_profile()

    def _browse_keystore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select keystore", "", "Keystores (*.keystore *.jks *.p12);;All files (*)")
        if path:
            self.keystore_edit.setText(path)

    def _browse_workdir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Work directory")
        if path:
            self.workdir_edit.setText(path)

    def _on_input_changed(self, text: str) -> None:
        text = text.strip()
        if not text or not Path(text).is_file():
            self.engine_chip.set_chip("No APK loaded", MUTED)
            self.apk_summary.setText("")
            return
        path = Path(text)
        try:
            info = inspect_apk(path)
        except InspectionError as exc:
            self.engine_chip.set_chip("Invalid APK", DANGER)
            self.apk_summary.setText(str(exc))
            return
        color = INFO if info.engine_guess != "Unknown" else WARNING
        self.engine_chip.set_chip(info.engine_guess, color)
        abis = ", ".join(info.native_abis) or "none"
        self.apk_summary.setText(
            f"{len(info.dex_files)} DEX  ·  ABIs: {abis}  ·  {info.entry_count} entries")
        self.output_edit.setText(str(path.with_name(f"{path.stem}_modded.apk")))
        self._refresh_compat()

    def _load_profile(self) -> None:
        text = self.profile_edit.text().strip()
        self._profile = None
        if text:
            try:
                self._profile = load_profile(Path(text))
            except ProfileError as exc:
                QMessageBox.critical(self, "Profile error", str(exc))
                self.profile_edit.clear()
        self._refresh_compat()

    def _refresh_compat(self) -> None:
        """Re-run the cheap, profile-only compatibility check for every module."""
        for module in ALL_MODULES:
            report = module.precheck(self._profile)
            chip, detail = self._module_widgets[module.key]
            chip.set_chip(report.status.value, STATUS_COLOR[report.status])
            targets = ", ".join(sorted(t.value for t in module.supported_targets))
            text = f"{module.description}\nTargets: {targets}"
            needs = report.status is CompatStatus.NEEDS_PROFILE
            if needs and report.messages:
                text += "\n" + report.messages[0]
            detail.setText(text)
            detail.setStyleSheet(f"color: {WARNING if needs else MUTED};")

    # ------------------------------------------------------------ keystore

    def _on_debug_toggle(self, on: bool) -> None:
        if on:
            self.keystore_edit.setText(str(DEBUG_KEYSTORE))
            self.alias_edit.setText("androiddebugkey")
            self.store_pw_edit.setText("android")
            self.key_pw_edit.setText("android")
        for edit in self._ks_edits:
            edit.setEnabled(not on)

    def _keystore_config(self) -> KeystoreConfig:
        if self.debug_ks.isChecked():
            return KeystoreConfig.android_debug()
        path = self.keystore_edit.text().strip()
        if not path:
            raise ValueError("Set a keystore path.")
        store = self.store_pw_edit.text()
        key = self.key_pw_edit.text() or store
        return KeystoreConfig(Path(path), self.alias_edit.text().strip(), store, key)

    def _on_generate(self) -> None:
        try:
            cfg = self._keystore_config()
        except ValueError as exc:
            QMessageBox.warning(self, "Keystore", str(exc))
            return
        if cfg.path.exists():
            QMessageBox.warning(self, "Keystore", f"{cfg.path} already exists. Choose another path.")
            return
        self._start_task("keystore",
                         lambda log: generate_keystore(ToolRunner(log, self._cancel), cfg))

    # ------------------------------------------------------------ export

    def _build_options(self) -> PipelineOptions:
        src = self.input_edit.text().strip()
        if not src:
            raise ValueError("Select an input APK first.")
        input_apk = Path(src)
        if not input_apk.is_file():
            raise ValueError(f"Input APK not found: {input_apk}")

        out = self.output_edit.text().strip()
        if not out:
            raise ValueError("Choose an output path.")
        output_apk = Path(out)
        if output_apk.suffix.lower() != ".apk":
            raise ValueError("The output file must end in .apk")
        if output_apk.resolve() == input_apk.resolve():
            raise ValueError("The output must differ from the input APK.")

        dry = self.dry_sw.isChecked()
        workdir = self.workdir_edit.text().strip()
        profile_text = self.profile_edit.text().strip()
        return PipelineOptions(
            input_apk=input_apk,
            output_apk=output_apk,
            module_keys=[m.key for m in ALL_MODULES if self._module_switches[m.key].isChecked()],
            profile_path=Path(profile_text) if profile_text else None,
            keystore=None if dry else self._keystore_config(),
            use_zipalign=self.zipalign_sw.isChecked(),
            zipalign_page_kb=int(self.page_seg.value()),
            dry_run=dry,
            strict=self.strict_sw.isChecked(),
            keep_workspace=self.keep_sw.isChecked(),
            workspace_root=Path(workdir) if workdir else None,
        )

    def _confirm(self, title: str, text: str) -> bool:
        reply = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        return reply == QMessageBox.StandardButton.Yes

    def _on_export(self) -> None:
        try:
            opts = self._build_options()
        except ValueError as exc:
            QMessageBox.warning(self, "Cannot export", str(exc))
            return
        if not opts.module_keys and not self._confirm(
                "No modules selected",
                "No patch modules are selected. This will only decompile, rebuild and re-sign. Continue?"):
            return
        if not opts.dry_run and opts.output_apk.exists() and not self._confirm(
                "Overwrite?", f"{opts.output_apk.name} already exists. Overwrite it?"):
            return

        self._stage = -1
        self.steps.set_current(-1)
        self._start_task("export", lambda log: PatchPipeline(opts, log, self._cancel).run())

    def _on_check_tools(self) -> None:
        def task(log: LogFn) -> None:
            for key, path, version in tool_report():
                if path:
                    log(f"[ OK ] {key:<10} {path}  ({version})")
                else:
                    log(f"[MISS] {key:<10} {TOOL_SPECS[key].install_hint}")

        self._start_task("tools", task)

    def _on_cancel(self) -> None:
        self._cancel.set()
        self._append_log("Cancellation requested…")

    # ------------------------------------------------------------ background tasks

    def _start_task(self, name: str, target: Callable[[LogFn], object]) -> None:
        if self._worker and self._worker.is_alive():
            QMessageBox.information(self, "Busy", "A task is already running.")
            return
        self._cancel.clear()
        self._set_busy(True)

        def runner() -> None:
            try:
                result = target(self._bridge.log_line.emit)
                self._bridge.task_done.emit(name, result, "")
            except Exception:  # never let a worker bug die silently
                self._bridge.task_done.emit(name, None, traceback.format_exc())

        self._worker = threading.Thread(target=runner, name=f"task-{name}", daemon=True)
        self._worker.start()

    def _set_busy(self, busy: bool) -> None:
        for btn in self._busy_widgets:
            btn.setEnabled(not busy)
        self._cancel_btn.setEnabled(busy)
        if busy:
            self._pulse.start()
            self._set_status("Working…", ACCENT_2)
        else:
            self._pulse.stop()
            self._set_status("Ready", MUTED)

    def _set_status(self, text: str, color: str) -> None:
        self._status.setText(text)
        self._status.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _on_task_done(self, name: str, result: object, error: str) -> None:
        self._set_busy(False)
        if error:
            self._append_log(error)
            self._set_status("Unexpected error", DANGER)
            QMessageBox.critical(self, "Task failed", "An unexpected error occurred. See the log.")
            return

        if name == "export" and isinstance(result, PipelineResult):
            if result.success and result.output_apk:
                self.steps.set_current(len(STAGES))
                self._set_status("Export complete", SUCCESS)
                QMessageBox.information(
                    self, "Export complete",
                    f"Signed APK written to:\n{result.output_apk}\n\n"
                    "If the original game is installed, uninstall it first. "
                    "The new signature will not match and Android will refuse to update it.")
            elif result.success:
                self.steps.set_current(len(STAGES))
                self._set_status("Dry run complete", SUCCESS)
            else:
                self.steps.set_current(max(self._stage, 0), failed=True)
                self._set_status("Export failed", DANGER)
        elif name == "keystore" and isinstance(result, Path):
            self._set_status("Keystore created", SUCCESS)
            QMessageBox.information(self, "Keystore created", f"Test keystore created:\n{result}")
        elif name == "tools":
            self._set_status("Tool check complete", SUCCESS)

    # ------------------------------------------------------------ log console

    def _append_log(self, line: str) -> None:
        self.console.append(line)
        if line.lstrip().startswith("ERROR"):
            self.steps.set_current(max(self._stage, 0), failed=True)
        stage = stage_for(line)
        if stage is not None and stage > self._stage:
            self._stage = stage
            self.steps.set_current(stage)

    def _save_log(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save log", "", "Log (*.log);;Text (*.txt)")
        if path:
            Path(path).write_text(self.console.content(), encoding="utf-8")

    def closeEvent(self, event) -> None:
        self._cancel.set()          # ask any running task to stop
        super().closeEvent(event)


def run_app() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont(ui_family(), 10))
    app.setStyleSheet(stylesheet())
    window = App()
    window.show()
    sys.exit(app.exec())