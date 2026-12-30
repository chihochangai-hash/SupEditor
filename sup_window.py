"""Qt window for browsing Blu-ray SUP captions and editing their times."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QLocale, QRect, QSettings, QSize, Qt
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QImage,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sup_i18n import format_note, get_language, set_language as set_ui_language, t
from sup_pgs import (
    Caption,
    SupError,
    SupStream,
    delta_ms_to_ticks,
    format_duration,
    format_time,
    linked_to_next,
    linked_to_previous,
    load_sup,
    parse_time_to_ticks,
    render_caption,
    revert_all,
    revert_caption,
    same_displayed_time,
    scale_all,
    set_caption_times,
    shift_all,
    shift_from_caption,
    write_sup,
)

FPS_PRESETS: list[tuple[str, float]] = [
    ("23.976", 24000 / 1001),
    ("24", 24.0),
    ("25", 25.0),
    ("29.97", 30000 / 1001),
    ("30", 30.0),
    ("50", 50.0),
    ("59.94", 60000 / 1001),
    ("60", 60.0),
]

_CAPTION_ROLE = Qt.ItemDataRole.UserRole
_MAX_PREVIEW_SCALE = 6.0


class ScreenMap(QWidget):
    """Small frame showing where the current bitmap sits."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.screen_w = 16
        self.screen_h = 9
        self.boxes: list[tuple[int, int, int, int]] = []
        self.setMinimumSize(QSize(220, 124))

    def set_caption(self, screen: tuple[int, int], boxes: list[tuple[int, int, int, int]]) -> None:
        self.screen_w = max(1, screen[0])
        self.screen_h = max(1, screen[1])
        self.boxes = boxes
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt name)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        area = self.rect().adjusted(8, 8, -8, -8)
        frame_w = area.width()
        frame_h = int(frame_w * self.screen_h / self.screen_w)
        if frame_h > area.height():
            frame_h = area.height()
            frame_w = int(frame_h * self.screen_w / self.screen_h)
        left = area.left() + (area.width() - frame_w) // 2
        top = area.top() + (area.height() - frame_h) // 2
        frame = QRect(left, top, frame_w, frame_h)
        painter.fillRect(frame, QColor("#101010"))
        painter.setPen(QColor("#8e8e93"))
        painter.drawRect(frame.adjusted(0, 0, -1, -1))
        painter.setBrush(QColor(255, 204, 0, 210))
        painter.setPen(QColor("#c47d00"))
        for x, y, width, height in self.boxes:
            mapped_x = left + int(x * frame_w / self.screen_w)
            mapped_y = top + int(y * frame_h / self.screen_h)
            mapped_w = max(2, int(width * frame_w / self.screen_w))
            mapped_h = max(2, int(height * frame_h / self.screen_h))
            painter.drawRect(mapped_x, mapped_y, mapped_w, mapped_h)
        painter.end()


class SupEditorWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.resize(1180, 760)
        self.setAcceptDrops(True)
        self.settings = QSettings("SupEditor", "SupEditor")
        self.stream: SupStream | None = None
        self.path: Path | None = None
        self.preview_image: QImage | None = None
        self._filling_fields = False
        self._nudge_buttons: list[tuple[QPushButton, str]] = []
        self._choose_initial_language()
        self._build_ui()
        self._bind_shortcuts()
        self._set_editing_enabled(False)
        self.set_language(get_language(), persist=False)

    def _choose_initial_language(self) -> None:
        saved = self.settings.value("language", "")
        if saved in ("zh", "en"):
            set_ui_language(str(saved))
            return
        name = QLocale.system().name().lower()
        set_ui_language("zh" if name.startswith("zh") else "en")

    def set_language(self, language: str, persist: bool = True) -> None:
        set_ui_language(language)
        chosen = get_language()
        self.action_lang_zh.setChecked(chosen == "zh")
        self.action_lang_en.setChecked(chosen == "en")
        if persist:
            self.settings.setValue("language", chosen)
        self._apply_font()
        self.retranslate()

    def _apply_font(self) -> None:
        family = "Microsoft JhengHei UI" if get_language() == "zh" else "Segoe UI"
        font = QFont(family, 10)
        self.setFont(font)
        app = QApplication.instance()
        if app is not None:
            app.setFont(font)

    def _build_ui(self) -> None:
        menubar = self.menuBar()
        self.file_menu = menubar.addMenu("")
        self.action_open = QAction(self)
        self.action_open.setShortcut(QKeySequence.StandardKey.Open)
        self.action_open.triggered.connect(self._choose_open)
        self.action_save = QAction(self)
        self.action_save.setShortcut(QKeySequence.StandardKey.Save)
        self.action_save.triggered.connect(self._save)
        self.action_save_as = QAction(self)
        self.action_save_as.setShortcut(QKeySequence.StandardKey.SaveAs)
        self.action_save_as.triggered.connect(self._save_as)
        self.action_quit = QAction(self)
        self.action_quit.triggered.connect(self.close)
        self.file_menu.addAction(self.action_open)
        self.file_menu.addAction(self.action_save)
        self.file_menu.addAction(self.action_save_as)
        self.file_menu.addSeparator()
        self.file_menu.addAction(self.action_quit)

        self.time_menu = menubar.addMenu("")
        self.action_revert_line = QAction(self)
        self.action_revert_line.triggered.connect(self._revert_line)
        self.action_revert_all = QAction(self)
        self.action_revert_all.triggered.connect(self._revert_all)
        self.time_menu.addAction(self.action_revert_line)
        self.time_menu.addAction(self.action_revert_all)

        self.language_menu = menubar.addMenu("")
        self.language_group = QActionGroup(self)
        self.language_group.setExclusive(True)
        self.action_lang_zh = QAction("繁體中文", self)
        self.action_lang_zh.setCheckable(True)
        self.action_lang_en = QAction("English", self)
        self.action_lang_en.setCheckable(True)
        self.language_group.addAction(self.action_lang_zh)
        self.language_group.addAction(self.action_lang_en)
        self.language_menu.addAction(self.action_lang_zh)
        self.language_menu.addAction(self.action_lang_en)
        self.action_lang_zh.triggered.connect(lambda: self.set_language("zh"))
        self.action_lang_en.triggered.connect(lambda: self.set_language("en"))

        self.help_menu = menubar.addMenu("")
        self.action_about = QAction(self)
        self.action_about.triggered.connect(self._about)
        self.help_menu.addAction(self.action_about)

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(10, 10, 10, 10)

        bar = QHBoxLayout()
        self.open_button = QPushButton()
        self.open_button.clicked.connect(self._choose_open)
        self.save_button = QPushButton()
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self._save)
        self.save_as_button = QPushButton()
        self.save_as_button.clicked.connect(self._save_as)
        bar.addWidget(self.open_button)
        bar.addWidget(self.save_button)
        bar.addWidget(self.save_as_button)
        bar.addStretch(1)
        layout.addLayout(bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(splitter, 1)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.forced_only = QCheckBox()
        self.forced_only.toggled.connect(self._reload_table)
        left_layout.addWidget(self.forced_only)
        self.table = QTableWidget(0, 5)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection)
        mono = QFont("Cascadia Mono")
        if not mono.exactMatch():
            mono = QFont("Consolas")
        mono.setPointSize(10)
        self.table.setFont(mono)
        left_layout.addWidget(self.table, 1)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(220)
        self.preview.setFrameShape(QFrame.Shape.StyledPanel)
        self.preview.setStyleSheet("background: #111111; color: #d1d1d6;")
        right_layout.addWidget(self.preview, 1)

        self.screen_map = ScreenMap()
        right_layout.addWidget(self.screen_map)

        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        right_layout.addWidget(self.info_label)

        self.line_group = QGroupBox()
        times_layout = QVBoxLayout(self.line_group)
        form = QFormLayout()
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("00:00:00.000")
        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("00:00:00.000")
        self.start_edit.setFont(mono)
        self.end_edit.setFont(mono)
        self.start_label = QLabel()
        self.end_label = QLabel()
        form.addRow(self.start_label, self._with_nudges(self.start_edit, self._nudge_start))
        form.addRow(self.end_label, self._with_nudges(self.end_edit, self._nudge_end))
        times_layout.addLayout(form)
        self.duration_label = QLabel()
        self.link_label = QLabel()
        self.link_label.setWordWrap(True)
        times_layout.addWidget(self.duration_label)
        times_layout.addWidget(self.link_label)
        row = QHBoxLayout()
        self.apply_button = QPushButton()
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.apply_current_times)
        self.revert_button = QPushButton()
        self.revert_button.clicked.connect(self._revert_line)
        row.addWidget(self.apply_button)
        row.addWidget(self.revert_button)
        row.addStretch(1)
        times_layout.addLayout(row)
        right_layout.addWidget(self.line_group)

        self.batch_group = QGroupBox()
        batch_layout = QVBoxLayout(self.batch_group)
        shift_row = QHBoxLayout()
        self.shift_ms = QSpinBox()
        self.shift_ms.setRange(-12 * 60 * 60 * 1000, 12 * 60 * 60 * 1000)
        self.shift_ms.setSingleStep(100)
        self.shift_ms.setSuffix(" ms")
        self.shift_ms.setValue(0)
        self.shift_all_button = QPushButton()
        self.shift_all_button.clicked.connect(self._shift_all)
        self.shift_from_button = QPushButton()
        self.shift_from_button.clicked.connect(self._shift_from_here)
        shift_row.addWidget(self.shift_ms, 1)
        shift_row.addWidget(self.shift_all_button)
        shift_row.addWidget(self.shift_from_button)
        batch_layout.addLayout(shift_row)

        fps_row = QHBoxLayout()
        self.source_fps = QComboBox()
        self.target_fps = QComboBox()
        for label, _value in FPS_PRESETS:
            self.source_fps.addItem(label)
            self.target_fps.addItem(label)
        self.source_fps.setCurrentIndex(0)
        self.target_fps.setCurrentIndex(2)
        self.factor = QDoubleSpinBox()
        self.factor.setRange(0.01, 10.0)
        self.factor.setDecimals(6)
        self.factor.setSingleStep(0.001)
        self.factor.setValue(1.0)
        self.scale_button = QPushButton()
        self.scale_button.clicked.connect(self._scale_all)
        self.source_fps_label = QLabel()
        self.target_fps_label = QLabel()
        fps_row.addWidget(self.source_fps_label)
        fps_row.addWidget(self.source_fps)
        fps_row.addWidget(self.target_fps_label)
        fps_row.addWidget(self.target_fps)
        fps_row.addWidget(QLabel("×"))
        fps_row.addWidget(self.factor)
        fps_row.addWidget(self.scale_button)
        batch_layout.addLayout(fps_row)
        self.factor_hint = QLabel()
        self.factor_hint.setWordWrap(True)
        batch_layout.addWidget(self.factor_hint)
        self.source_fps.currentIndexChanged.connect(self._fill_factor_from_fps)
        self.target_fps.currentIndexChanged.connect(self._fill_factor_from_fps)
        self._fill_factor_from_fps()

        jump_row = QHBoxLayout()
        self.jump_edit = QLineEdit()
        self.jump_edit.returnPressed.connect(self._jump_to_time)
        self.jump_button = QPushButton()
        self.jump_button.clicked.connect(self._jump_to_time)
        jump_row.addWidget(self.jump_edit, 1)
        jump_row.addWidget(self.jump_button)
        batch_layout.addLayout(jump_row)
        right_layout.addWidget(self.batch_group)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([520, 640])

        self.setStatusBar(QStatusBar())
        self.setStyleSheet(
            """
            QPushButton#primary {
                background: #007AFF;
                color: white;
                border: none;
                border-radius: 6px;
                padding: 6px 12px;
            }
            QPushButton#primary:hover { background: #0056b3; }
            QPushButton { padding: 4px 8px; }
            """
        )

    def retranslate(self) -> None:
        self.file_menu.setTitle(t("menu_file"))
        self.time_menu.setTitle(t("menu_time"))
        self.language_menu.setTitle(t("menu_language"))
        self.help_menu.setTitle(t("menu_help"))
        self.action_open.setText(t("action_open"))
        self.action_save.setText(t("action_save"))
        self.action_save_as.setText(t("action_save_as"))
        self.action_quit.setText(t("action_quit"))
        self.action_revert_line.setText(t("action_revert_line"))
        self.action_revert_all.setText(t("action_revert_all"))
        self.action_about.setText(t("action_about"))
        self.open_button.setText(t("open"))
        self.save_button.setText(t("save"))
        self.save_as_button.setText(t("save_as"))
        self.forced_only.setText(t("forced_only"))
        self.table.setHorizontalHeaderLabels(
            ["#", t("col_start"), t("col_end"), t("col_duration"), t("col_marks")]
        )
        self.line_group.setTitle(t("group_line"))
        self.batch_group.setTitle(t("group_batch"))
        self.start_label.setText(t("start"))
        self.end_label.setText(t("end"))
        self.apply_button.setText(t("apply_line"))
        self.revert_button.setText(t("revert_line"))
        self.shift_all_button.setText(t("shift_all"))
        self.shift_from_button.setText(t("shift_from"))
        self.source_fps_label.setText(t("fps_source"))
        self.target_fps_label.setText(t("fps_target"))
        self.scale_button.setText(t("scale_all"))
        self.jump_edit.setPlaceholderText(t("jump_placeholder"))
        self.jump_button.setText(t("jump"))
        for button, key in self._nudge_buttons:
            button.setText(t(key))
        self._update_factor_hint()
        self._refresh_title()
        if self.stream is None:
            self.preview.setPixmap(QPixmap())
            self.preview.setText(t("preview_welcome"))
            self.info_label.setText(t("info_bitmap"))
            self.duration_label.setText(t("duration_empty"))
            self.statusBar().showMessage(t("status_welcome"))
        else:
            self._reload_table(self._selected_index())

    def _with_nudges(self, edit: QLineEdit, handler) -> QWidget:
        wrap = QWidget()
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(edit, 1)
        for key, delta in (
            ("nudge_m1s", -1000),
            ("nudge_m01s", -100),
            ("nudge_p01s", 100),
            ("nudge_p1s", 1000),
        ):
            button = QPushButton()
            button.clicked.connect(lambda _checked=False, amount=delta: handler(amount))
            self._nudge_buttons.append((button, key))
            row.addWidget(button)
        return wrap

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, self._save_as)

    def _set_editing_enabled(self, enabled: bool) -> None:
        self.save_button.setEnabled(enabled and self.stream is not None)

    def _fill_factor_from_fps(self) -> None:
        source = FPS_PRESETS[self.source_fps.currentIndex()][1]
        target = FPS_PRESETS[self.target_fps.currentIndex()][1]
        self.factor.setValue(source / target)
        self._update_factor_hint()

    def _update_factor_hint(self) -> None:
        self.factor_hint.setText(
            t(
                "factor_hint",
                source=self.source_fps.currentText(),
                target=self.target_fps.currentText(),
                factor=self.factor.value(),
            )
        )

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.suffix.lower() == ".sup" and path.is_file():
                self._open_if_safe(path)
                event.acceptProposedAction()
                return
        event.ignore()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._rescale_preview()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._confirm_discard():
            event.ignore()
            return
        super().closeEvent(event)

    def _choose_open(self) -> None:
        if not self._confirm_discard():
            return
        directory = self.settings.value("lastDir", str(Path.home()))
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            t("open_dialog"),
            str(directory),
            t("open_filter"),
        )
        if not chosen:
            return
        path = Path(chosen)
        self.settings.setValue("lastDir", str(path.parent))
        self._open_if_safe(path)

    def _open_if_safe(self, path: Path) -> None:
        try:
            self.open_path(path)
        except OSError as exc:
            QMessageBox.warning(self, t("cannot_open"), str(exc))
        except SupError as exc:
            QMessageBox.warning(self, t("cannot_read"), str(exc))

    def open_path(self, path: Path) -> None:
        stream = load_sup(path.read_bytes())
        self.stream = stream
        self.path = path
        self.forced_only.setChecked(False)
        keep = 0 if stream.captions else None
        self._reload_table(keep)
        self._set_editing_enabled(True)
        self._refresh_title()
        extra = ""
        if stream.warnings:
            extra = " " + " ".join(format_note(note) for note in stream.warnings[:2])
        screen = ""
        if stream.captions:
            first = stream.captions[0]
            screen = t("opened_screen", w=first.screen_w, h=first.screen_h)
        self.statusBar().showMessage(
            t("opened", name=path.name, count=len(stream.captions), screen=screen, extra=extra)
        )

    def _save(self) -> None:
        if self.stream is None:
            return
        if self.path is None:
            self._save_as()
            return
        self.save_path(self.path, confirm=True)

    def _save_as(self) -> None:
        if self.stream is None:
            return
        directory = self.path.parent if self.path is not None else Path.home()
        suggested = "edited.sup"
        if self.path is not None:
            suggested = f"{self.path.stem}.timed.sup"
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            t("save_dialog"),
            str(directory / suggested),
            "Blu-ray SUP (*.sup)",
        )
        if not chosen:
            return
        path = Path(chosen)
        if path.suffix.lower() != ".sup":
            path = path.with_suffix(".sup")
        self.save_path(path, confirm=path.exists())
        self.path = path
        self._refresh_title()

    def save_path(self, path: Path, confirm: bool = True) -> None:
        if self.stream is None:
            return
        if confirm and path.exists():
            answer = QMessageBox.question(
                self,
                t("overwrite_title"),
                t("overwrite_body", name=path.name),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        data = write_sup(self.stream)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
        self.statusBar().showMessage(t("saved", name=path.name, size=len(data)))
        self._refresh_title()

    def apply_current_times(self) -> None:
        stream = self.stream
        index = self._selected_index()
        if stream is None or index is None:
            return
        caption = stream.captions[index]
        try:
            new_start = (
                caption.start_ticks
                if same_displayed_time(caption.start_ticks, self.start_edit.text())
                else parse_time_to_ticks(self.start_edit.text())
            )
            new_end = (
                caption.end_ticks
                if same_displayed_time(caption.end_ticks, self.end_edit.text())
                else parse_time_to_ticks(self.end_edit.text())
            )
            inserted_before = len(caption.inserted)
            set_caption_times(stream, index, new_start, new_end)
        except SupError as exc:
            QMessageBox.warning(self, t("cannot_edit_time"), str(exc))
            return
        note = t("applied")
        if len(caption.inserted) > inserted_before:
            note = t("applied_clear")
        self._after_edit(index, note)

    def _nudge_start(self, delta_ms: int) -> None:
        self._nudge(delta_ms, move_end=False)

    def _nudge_end(self, delta_ms: int) -> None:
        self._nudge(delta_ms, move_end=True)

    def _nudge(self, delta_ms: int, move_end: bool) -> None:
        stream = self.stream
        index = self._selected_index()
        if stream is None or index is None:
            return
        caption = stream.captions[index]
        delta = delta_ms_to_ticks(delta_ms)
        new_start = caption.start_ticks + (delta if not move_end else 0)
        new_end = caption.end_ticks + (delta if move_end else 0)
        try:
            inserted_before = len(caption.inserted)
            set_caption_times(stream, index, new_start, new_end)
        except SupError as exc:
            QMessageBox.warning(self, t("cannot_edit_time"), str(exc))
            return
        note = t("nudged")
        if len(caption.inserted) > inserted_before:
            note = t("nudged_clear")
        self._after_edit(index, note)

    def _shift_all(self) -> None:
        self._shift(from_here=False)

    def _shift_from_here(self) -> None:
        self._shift(from_here=True)

    def _shift(self, from_here: bool) -> None:
        stream = self.stream
        if stream is None or not stream.captions:
            return
        delta_ms = self.shift_ms.value()
        if delta_ms == 0:
            self.statusBar().showMessage(t("shift_zero"))
            return
        index = self._selected_index()
        if from_here and index is None:
            QMessageBox.information(self, t("need_selection_title"), t("need_selection_body"))
            return
        if from_here:
            assert index is not None
            text = t("shift_from_body", n=index + 1, ms=delta_ms)
        else:
            text = t("shift_all_body", count=len(stream.captions), ms=delta_ms)
        if not self._confirm(t("shift_title"), text):
            return
        try:
            if from_here:
                assert index is not None
                clamped = shift_from_caption(stream, index, delta_ms_to_ticks(delta_ms))
            else:
                clamped = shift_all(stream, delta_ms_to_ticks(delta_ms))
        except SupError as exc:
            QMessageBox.warning(self, t("cannot_shift"), str(exc))
            return
        note = t("shifted_clamped") if clamped else t("shifted")
        self._after_edit(index if index is not None else 0, note)

    def _scale_all(self) -> None:
        stream = self.stream
        if stream is None or not stream.captions:
            return
        factor = self.factor.value()
        if abs(factor - 1.0) < 1e-9:
            self.statusBar().showMessage(t("factor_one"))
            return
        sample = format_time(int(round(90_000 * 3600 * factor)))
        text = t("scale_body", count=len(stream.captions), factor=factor, sample=sample)
        if not self._confirm(t("scale_title"), text):
            return
        try:
            scale_all(stream, factor)
        except SupError as exc:
            QMessageBox.warning(self, t("cannot_scale"), str(exc))
            return
        index = self._selected_index()
        self._after_edit(0 if index is None else index, t("scaled"))

    def _revert_line(self) -> None:
        stream = self.stream
        index = self._selected_index()
        if stream is None or index is None:
            return
        revert_caption(stream, index)
        self._after_edit(index, t("reverted_line"))

    def _revert_all(self) -> None:
        stream = self.stream
        if stream is None:
            return
        if not self._confirm(t("revert_all_title"), t("revert_all_body")):
            return
        revert_all(stream)
        index = self._selected_index()
        self._after_edit(0 if index is None else index, t("reverted_all"))

    def _jump_to_time(self) -> None:
        stream = self.stream
        if stream is None or not stream.captions:
            return
        try:
            ticks = parse_time_to_ticks(self.jump_edit.text())
        except SupError as exc:
            self.statusBar().showMessage(str(exc))
            return
        chosen = _caption_index_at(stream, ticks)
        if chosen is None:
            self.statusBar().showMessage(t("no_captions"))
            return
        if self.forced_only.isChecked() and not stream.captions[chosen].forced:
            self.forced_only.setChecked(False)
        self._select_caption(chosen)
        self.statusBar().showMessage(t("jumped", n=chosen + 1))

    def _after_edit(self, index: int | None, note: str) -> None:
        self._reload_table(index)
        self._refresh_title()
        self.statusBar().showMessage(note)

    def _reload_table(self, keep_index: int | None = None) -> None:
        if keep_index is None:
            keep_index = self._selected_index()
        stream = self.stream
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        if stream is not None:
            forced_only = self.forced_only.isChecked()
            for index, caption in enumerate(stream.captions):
                if forced_only and not caption.forced:
                    continue
                row = self.table.rowCount()
                self.table.insertRow(row)
                number = QTableWidgetItem(str(index + 1))
                number.setData(_CAPTION_ROLE, index)
                marks = _marks(stream, index, caption)
                values = [
                    number,
                    QTableWidgetItem(format_time(caption.start_ticks)),
                    QTableWidgetItem(format_time(caption.end_ticks)),
                    QTableWidgetItem(format_duration(caption.duration_ticks)),
                    QTableWidgetItem(marks),
                ]
                for column, item in enumerate(values):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        if keep_index is not None:
            self._select_caption(keep_index)
        elif self.table.rowCount() == 0:
            self._show_caption(None)

    def _select_caption(self, index: int) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(_CAPTION_ROLE) == index:
                self.table.setCurrentCell(row, 0)
                self.table.scrollToItem(item)
                self._show_caption(index)
                return
        if self.table.rowCount():
            self.table.setCurrentCell(0, 0)
            self._on_selection()
        else:
            self._show_caption(None)

    def _on_selection(self) -> None:
        self._show_caption(self._selected_index())

    def _selected_index(self) -> int | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        value = item.data(_CAPTION_ROLE)
        if value is None:
            return None
        return int(value)

    def _show_caption(self, index: int | None) -> None:
        stream = self.stream
        if stream is None:
            self.preview_image = None
            self.preview.setPixmap(QPixmap())
            self.preview.setText(t("preview_welcome"))
            self.screen_map.set_caption((16, 9), [])
            self.info_label.setText(t("info_bitmap"))
            self._filling_fields = True
            self.start_edit.clear()
            self.end_edit.clear()
            self._filling_fields = False
            self.duration_label.setText(t("duration_empty"))
            self.link_label.setText("")
            return
        if index is None or not (0 <= index < len(stream.captions)):
            self.preview_image = None
            self.preview.setPixmap(QPixmap())
            self.preview.setText(t("preview_none"))
            self.screen_map.set_caption((16, 9), [])
            self.info_label.setText(t("info_bitmap"))
            self._filling_fields = True
            self.start_edit.clear()
            self.end_edit.clear()
            self._filling_fields = False
            self.duration_label.setText(t("duration_empty"))
            self.link_label.setText("")
            return
        caption = stream.captions[index]
        rendered = render_caption(caption)
        if rendered.empty:
            self.preview_image = None
            self.preview.setPixmap(QPixmap())
            self.preview.setText(t("preview_empty"))
            self.screen_map.set_caption((caption.screen_w, caption.screen_h), [])
        else:
            image = QImage(
                rendered.rgba,
                rendered.width,
                rendered.height,
                rendered.width * 4,
                QImage.Format.Format_RGBA8888,
            ).copy()
            self.preview_image = image
            self._rescale_preview()
            self.screen_map.set_caption(
                (rendered.screen_w, rendered.screen_h),
                [(rendered.x, rendered.y, rendered.width, rendered.height)],
            )
        colors = len(caption.palette)
        where = t("where_none")
        if not rendered.empty:
            where = t(
                "where_bitmap",
                w=rendered.width,
                h=rendered.height,
                x=rendered.x,
                y=rendered.y,
            )
        forced = t("forced_suffix") if caption.forced else ""
        self.info_label.setText(
            t(
                "info_line",
                n=index + 1,
                sw=caption.screen_w,
                sh=caption.screen_h,
                where=where,
                colors=colors,
                forced=forced,
            )
        )
        self._filling_fields = True
        self.start_edit.setText(format_time(caption.start_ticks))
        self.end_edit.setText(format_time(caption.end_ticks))
        self._filling_fields = False
        self.duration_label.setText(t("duration", time=format_duration(caption.duration_ticks)))
        notes: list[str] = []
        if linked_to_previous(stream, index):
            notes.append(t("link_prev"))
        if linked_to_next(stream, index):
            notes.append(t("link_next"))
        self.link_label.setText("\n".join(notes))

    def _rescale_preview(self) -> None:
        image = self.preview_image
        if image is None or image.isNull():
            return
        available_w = max(40, self.preview.width() - 16)
        available_h = max(40, self.preview.height() - 16)
        factor = min(available_w / image.width(), available_h / image.height(), _MAX_PREVIEW_SCALE)
        width = max(1, int(image.width() * factor))
        height = max(1, int(image.height() * factor))
        pixmap = QPixmap.fromImage(image).scaled(
            width,
            height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview.setPixmap(pixmap)
        self.preview.setText("")

    def _refresh_title(self) -> None:
        name = self.path.name if self.path is not None else t("untitled")
        dirty = "*" if self.stream is not None and self.stream.is_modified() else ""
        self.setWindowTitle(f"{dirty}{name} — {t('app_name')}")

    def _confirm_discard(self) -> bool:
        if self.stream is None or not self.stream.is_modified():
            return True
        answer = QMessageBox.question(
            self,
            t("discard_title"),
            t("discard_body"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(self, title, text)
        return answer == QMessageBox.StandardButton.Yes

    def _about(self) -> None:
        QMessageBox.information(self, t("app_name"), t("about_body"))


def _marks(stream: SupStream, index: int, caption: Caption) -> str:
    marks: list[str] = []
    if caption.forced:
        marks.append(t("mark_forced"))
    if linked_to_next(stream, index):
        marks.append(t("mark_linked"))
    return " ".join(marks)


def _caption_index_at(stream: SupStream, ticks: int) -> int | None:
    if not stream.captions:
        return None
    for index, caption in enumerate(stream.captions):
        if caption.duration_ticks == 0 and caption.start_ticks == ticks:
            return index
        if caption.start_ticks <= ticks < caption.end_ticks:
            return index
    for index, caption in enumerate(stream.captions):
        if caption.start_ticks >= ticks:
            return index
    return len(stream.captions) - 1


def main() -> None:
    app = QApplication(sys.argv)
    window = SupEditorWindow()
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
        if path.is_file():
            try:
                window.open_path(path)
            except (OSError, SupError) as exc:
                QMessageBox.warning(window, t("cannot_open"), str(exc))
    window.show()
    sys.exit(app.exec())
