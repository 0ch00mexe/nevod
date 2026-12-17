"""Главное окно Nevod в строгом стиле 0ch00mexe (матовый монохром, Dark/Light)."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

from ..constants import (
    APP_NAME,
    APP_SLUG,
    DEFAULT_MEDIA_QUALITY,
    MAX_IMPORT_FILE_BYTES,
    MEDIA_QUALITIES,
    __version__,
)
from ..core import (
    STATUS_LABELS_RU,
    Engine,
    Job,
    Status,
    config_dir,
    default_downloads_dir,
    disk_free_bytes,
    extract_links,
    human_size,
    open_path,
)
from ..security import SecurityError, safe_name, secure_write_text
from .icon import make_app_icon
from .qt_compat import (
    QAction,
    QApplication,
    QCheckBox,
    QColor,
    QComboBox,
    QDoubleSpinBox,
    QDragEnterEvent,
    QDropEvent,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QObject,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    Qt,
    QTableWidget,
    QTableWidgetItem,
    QUrl,
    QVBoxLayout,
    QWidget,
    Signal,
)
from .theme import PALETTES, build_stylesheet

SETTINGS_PATH = config_dir() / "settings.json"


def _load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _save_settings(data: dict) -> None:
    try:
        secure_write_text(SETTINGS_PATH, json.dumps(data, ensure_ascii=False, indent=2))
    except OSError:
        pass


def _section_header(title: str) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 4, 0, 2)
    lay.setSpacing(10)

    lbl = QLabel(title)
    lbl.setProperty("role", "section")
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lay.addWidget(lbl)

    line = QFrame()
    line.setProperty("role", "rule")
    line.setFrameShape(QFrame.Shape.HLine)
    lay.addWidget(line, 1)
    return box


class _Signals(QObject):
    job_updated = Signal(int)
    batch_finished = Signal()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} // v{__version__}")
        self.setWindowIcon(make_app_icon())
        self.resize(1060, 760)
        self.setMinimumSize(860, 600)
        self.setAcceptDrops(True)

        self._signals = _Signals()
        self._signals.job_updated.connect(self._refresh_row)
        self._signals.batch_finished.connect(self._on_batch_finished)

        self._jobs: list[Job] = []
        self._engine: Engine | None = None
        self._worker_thread: threading.Thread | None = None
        self._running = False
        self._mode = "idle"  # "idle" | "inspect" | "download"

        settings = _load_settings()
        self._theme = settings.get("theme", "dark")
        if self._theme not in PALETTES:
            self._theme = "dark"

        self._build_ui(settings)
        self._apply_theme(self._theme)
        self._update_link_count()

    # ------------------------------------------------------------------ #
    # Построение интерфейса по спецификации 0ch00mexe
    # ------------------------------------------------------------------ #
    def _build_ui(self, settings: dict) -> None:
        outer = QWidget()
        outer.setObjectName("CentralRoot")
        self.setCentralWidget(outer)

        outer_lay = QVBoxLayout(outer)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(0)

        # 0. Терминальный верхний статус-бар
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(42)
        top_lay = QHBoxLayout(top_bar)
        top_lay.setContentsMargins(16, 0, 16, 0)
        top_lay.setSpacing(8)

        d1 = QLabel("●")
        d1.setObjectName("DotPrimary")
        d2 = QLabel("○")
        d2.setObjectName("DotMuted")
        d3 = QLabel("○")
        d3.setObjectName("DotMuted")
        top_lay.addWidget(d1)
        top_lay.addWidget(d2)
        top_lay.addWidget(d3)

        path_lbl = QLabel(f"~/{APP_SLUG}_")
        path_lbl.setObjectName("TopPath")
        path_lbl.setTextFormat(Qt.TextFormat.PlainText)
        top_lay.addWidget(path_lbl)

        top_lay.addStretch(1)

        meta_lbl = QLabel(f"LOCAL-FIRST  /  ZERO TELEMETRY  /  v{__version__}")
        meta_lbl.setObjectName("TopMeta")
        meta_lbl.setTextFormat(Qt.TextFormat.PlainText)
        top_lay.addWidget(meta_lbl)

        self.btn_theme = QPushButton("LIGHT")
        self.btn_theme.setObjectName("ThemeBtn")
        self.btn_theme.setToolTip("Переключить тему (матовая тёмная / матовая светлая)")
        self.btn_theme.clicked.connect(self._toggle_theme)
        top_lay.addWidget(self.btn_theme)
        outer_lay.addWidget(top_bar)

        # Основная рабочая область
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        # 01 // НАЗНАЧЕНИЕ
        root.addWidget(_section_header("01 // НАЗНАЧЕНИЕ"))

        dest_row = QHBoxLayout()
        dest_row.setSpacing(8)
        lbl_dest = QLabel("ПАПКА ЗАГРУЗОК")
        lbl_dest.setProperty("role", "field-label")
        lbl_dest.setFixedWidth(132)
        dest_row.addWidget(lbl_dest)

        self.dest_edit = QLineEdit(settings.get("base_dir") or str(default_downloads_dir()))
        dest_row.addWidget(self.dest_edit, 1)

        btn_browse = QPushButton("ОБЗОР")
        btn_browse.clicked.connect(self._choose_dir)
        dest_row.addWidget(btn_browse)

        btn_open = QPushButton("ОТКРЫТЬ")
        btn_open.clicked.connect(self._open_target_dir)
        dest_row.addWidget(btn_open)
        root.addLayout(dest_row)

        proj_row = QHBoxLayout()
        proj_row.setSpacing(8)
        lbl_proj = QLabel("ПРОЕКТ (ОПЦ.)")
        lbl_proj.setProperty("role", "field-label")
        lbl_proj.setFixedWidth(132)
        proj_row.addWidget(lbl_proj)

        self.project_edit = QLineEdit()
        self.project_edit.setPlaceholderText(
            "Подпапка внутри загрузок. Если пусто — папки из ссылок сохраняются как есть."
        )
        proj_row.addWidget(self.project_edit, 1)
        root.addLayout(proj_row)

        # Строка параметров: потоки, лимит скорости, автоманифест
        opts_row = QHBoxLayout()
        opts_row.setSpacing(14)
        lbl_opts = QLabel("ПАРАМЕТРЫ")
        lbl_opts.setProperty("role", "field-label")
        lbl_opts.setFixedWidth(126)
        opts_row.addWidget(lbl_opts)

        lbl_thr = QLabel("ПОТОКОВ")
        lbl_thr.setProperty("role", "field-label")
        opts_row.addWidget(lbl_thr)

        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 8)
        self.threads_spin.setButtonSymbols(QSpinBox.ButtonSymbols.PlusMinus)
        self.threads_spin.setValue(int(settings.get("file_workers", 3)))
        self.threads_spin.setToolTip("Общее число одновременно скачиваемых файлов по всей очереди")
        opts_row.addWidget(self.threads_spin)

        lbl_lim = QLabel("ЛИМИТ (МБ/С)")
        lbl_lim.setProperty("role", "field-label")
        opts_row.addWidget(lbl_lim)

        self.limit_spin = QDoubleSpinBox()
        self.limit_spin.setRange(0.0, 500.0)
        self.limit_spin.setSingleStep(1.0)
        self.limit_spin.setDecimals(1)
        self.limit_spin.setSpecialValueText("∞")
        self.limit_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.PlusMinus)
        self.limit_spin.setValue(float(settings.get("speed_limit_mbps", 0.0)))
        self.limit_spin.setToolTip("Ограничение общей скорости скачивания в МБ/с (0 = без лимита)")
        opts_row.addWidget(self.limit_spin)

        lbl_q = QLabel("ВИДЕО")
        lbl_q.setProperty("role", "field-label")
        opts_row.addWidget(lbl_q)

        self.quality_combo = QComboBox()
        for q_val, q_lbl in (
            ("best", "BEST"),
            ("1080p", "1080p"),
            ("720p", "720p"),
            ("audio", "AUDIO"),
        ):
            self.quality_combo.addItem(q_lbl, q_val)
        saved_q = str(settings.get("media_quality", DEFAULT_MEDIA_QUALITY))
        idx = self.quality_combo.findData(saved_q if saved_q in MEDIA_QUALITIES else DEFAULT_MEDIA_QUALITY)
        if idx >= 0:
            self.quality_combo.setCurrentIndex(idx)
        self.quality_combo.setToolTip("Качество для видеохостингов (YouTube, VK, Rutube, Vimeo и др.)")
        opts_row.addWidget(self.quality_combo)

        self.manifest_chk = QCheckBox("МАНИФЕСТ + SHA-256")
        self.manifest_chk.setChecked(bool(settings.get("write_manifest", False)))
        self.manifest_chk.setToolTip(
            "После завершения создавать MANIFEST.txt и SHA256SUMS.txt в папке проекта"
        )
        opts_row.addWidget(self.manifest_chk)

        opts_row.addStretch(1)
        root.addLayout(opts_row)

        # Сплиттер: 02 // ССЫЛКИ и 03 // ОЧЕРЕДЬ
        splitter = QSplitter(Qt.Orientation.Vertical)

        # -- 02 // ССЫЛКИ --
        top_box = QWidget()
        top_box_lay = QVBoxLayout(top_box)
        top_box_lay.setContentsMargins(0, 4, 0, 0)
        top_box_lay.setSpacing(8)
        top_box_lay.addWidget(_section_header("02 // ССЫЛКИ"))

        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)
        prov_lbl = QLabel(
            "MAIL.RU · YANDEX · GDRIVE · DROPBOX · MEGA · YOUTUBE · VK · RUTUBE · +6"
        )
        prov_lbl.setProperty("role", "meta")
        prov_lbl.setTextFormat(Qt.TextFormat.PlainText)
        tools_row.addWidget(prov_lbl, 1)

        btn_load = QPushButton("ИЗ .TXT")
        btn_load.clicked.connect(self._load_txt_file)
        tools_row.addWidget(btn_load)

        btn_paste = QPushButton("БУФЕР")
        btn_paste.clicked.connect(self._paste_clipboard)
        tools_row.addWidget(btn_paste)

        btn_clear = QPushButton("ОЧИСТИТЬ")
        btn_clear.clicked.connect(self._clear_input)
        tools_row.addWidget(btn_clear)
        top_box_lay.addLayout(tools_row)

        self.links_edit = QPlainTextEdit()
        self.links_edit.setPlaceholderText(
            "Вставьте публичные ссылки по одной на строку (можно 20–30 и более)\n"
            "или перетащите .txt файл в окно. Строки с # игнорируются."
        )
        self.links_edit.textChanged.connect(self._update_link_count)
        top_box_lay.addWidget(self.links_edit)
        splitter.addWidget(top_box)

        # -- 03 // ОЧЕРЕДЬ --
        bot_box = QWidget()
        bot_box_lay = QVBoxLayout(bot_box)
        bot_box_lay.setContentsMargins(0, 4, 0, 0)
        bot_box_lay.setSpacing(8)
        bot_box_lay.addWidget(_section_header("03 // ОЧЕРЕДЬ"))

        act_row = QHBoxLayout()
        act_row.setSpacing(8)

        self.btn_start = QPushButton("СКАЧАТЬ  →")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.clicked.connect(self._start_download)
        act_row.addWidget(self.btn_start)

        self.btn_check = QPushButton("ПРОВЕРИТЬ")
        self.btn_check.setToolTip("Разведка без скачивания: проверить ссылки, общий вес и место на диске")
        self.btn_check.clicked.connect(self._start_inspect)
        act_row.addWidget(self.btn_check)

        self.btn_stop = QPushButton("ОСТАНОВИТЬ")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_download)
        act_row.addWidget(self.btn_stop)

        self.btn_retry = QPushButton("ПОВТОРИТЬ ОШИБКИ")
        self.btn_retry.setEnabled(False)
        self.btn_retry.clicked.connect(self._retry_failed)
        act_row.addWidget(self.btn_retry)

        self.btn_report = QPushButton("ОТЧЁТ ПО БИТЫМ")
        self.btn_report.setEnabled(False)
        self.btn_report.clicked.connect(self._export_errors)
        act_row.addWidget(self.btn_report)

        act_row.addStretch(1)

        self.lbl_count = QLabel("ССЫЛОК: 0")
        self.lbl_count.setProperty("role", "meta")
        self.lbl_count.setTextFormat(Qt.TextFormat.PlainText)
        act_row.addWidget(self.lbl_count)
        bot_box_lay.addLayout(act_row)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["СЕРВИС", "ПРОЕКТ / ССЫЛКА", "СТАТУС", "ПРОГРЕСС / ВЕС", "ДЕТАЛИ"]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._row_context_menu)
        self.table.doubleClicked.connect(self._open_row_dir)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        bot_box_lay.addWidget(self.table)

        splitter.addWidget(bot_box)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, 1)
        outer_lay.addWidget(body, 1)

        # Нижний статус-бар + плоский прогресс-бар
        footer = QFrame()
        footer.setObjectName("FooterBar")
        foot_lay = QVBoxLayout(footer)
        foot_lay.setContentsMargins(20, 8, 20, 10)
        foot_lay.setSpacing(6)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        foot_lay.addWidget(self.progress_bar)

        self.lbl_summary = QLabel("ГОТОВ К РАБОТЕ")
        self.lbl_summary.setObjectName("SummaryLabel")
        self.lbl_summary.setTextFormat(Qt.TextFormat.PlainText)
        foot_lay.addWidget(self.lbl_summary)
        outer_lay.addWidget(footer)

    # ------------------------------------------------------------------ #
    # Тема и настройки
    # ------------------------------------------------------------------ #
    def _apply_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.setStyleSheet(build_stylesheet(theme_name))
        self.btn_theme.setText("LIGHT" if theme_name == "dark" else "DARK")
        for row in range(len(self._jobs)):
            self._apply_row_colors(row)

    def _toggle_theme(self) -> None:
        next_theme = "light" if self._theme == "dark" else "dark"
        self._apply_theme(next_theme)
        self._persist_settings()

    def _persist_settings(self) -> None:
        base_str = self.dest_edit.text().strip() or str(default_downloads_dir())
        _save_settings(
            {
                "base_dir": base_str,
                "file_workers": self.threads_spin.value(),
                "speed_limit_mbps": round(self.limit_spin.value(), 1),
                "media_quality": str(self.quality_combo.currentData() or DEFAULT_MEDIA_QUALITY),
                "write_manifest": self.manifest_chk.isChecked(),
                "theme": self._theme,
            }
        )

    # ------------------------------------------------------------------ #
    # Drag & Drop (.txt файлы со ссылками)
    # ------------------------------------------------------------------ #
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls: list[QUrl] = event.mimeData().urls()
        added: list[str] = []
        for u in urls:
            p = Path(u.toLocalFile())
            if p.is_file() and p.stat().st_size <= MAX_IMPORT_FILE_BYTES:
                try:
                    text = p.read_text("utf-8", errors="ignore")
                    added.extend(extract_links(text))
                except OSError:
                    pass
        if added:
            self._append_links(added)

    # ------------------------------------------------------------------ #
    # Диалоги и действия пользователя
    # ------------------------------------------------------------------ #
    def _show_notice(self, title: str, text: str, *, warning: bool = False) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setIcon(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Information)
        box.setText(text)
        box.exec()

    def _choose_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Выберите папку для загрузок", self.dest_edit.text())
        if d:
            self.dest_edit.setText(d)

    def _target_dir(self) -> tuple[Path, bool]:
        base = Path(self.dest_edit.text().strip() or str(default_downloads_dir())).expanduser()
        proj = self.project_edit.text().strip()
        if proj:
            return base / safe_name(proj), True
        return base, False

    def _open_target_dir(self) -> None:
        d, _ = self._target_dir()
        d.mkdir(parents=True, exist_ok=True)
        try:
            open_path(d)
        except SecurityError as exc:
            self._show_notice(APP_NAME, str(exc), warning=True)

    def _load_txt_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите текстовый файл со ссылками",
            str(Path.home()),
            "Текстовые файлы (*.txt *.list *.csv);;Все файлы (*)",
        )
        if not path:
            return
        p = Path(path)
        try:
            if p.stat().st_size > MAX_IMPORT_FILE_BYTES:
                self._show_notice(APP_NAME, "Файл слишком большой (лимит 10 МБ).", warning=True)
                return
            text = p.read_text("utf-8", errors="ignore")
        except OSError as exc:
            self._show_notice(APP_NAME, f"Не удалось прочитать файл:\n{exc}", warning=True)
            return
        links = extract_links(text)
        if not links:
            self._show_notice(APP_NAME, "В файле не найдено ни одной ссылки (http/https).")
            return
        self._append_links(links)

    def _paste_clipboard(self) -> None:
        cb = QApplication.clipboard()
        if cb and cb.text():
            links = extract_links(cb.text())
            if links:
                self._append_links(links)
            else:
                self.links_edit.insertPlainText(cb.text())

    def _append_links(self, new_links: list[str]) -> None:
        existing = set(extract_links(self.links_edit.toPlainText()))
        fresh = [u for u in new_links if u not in existing]
        if not fresh:
            return
        cur = self.links_edit.toPlainText().rstrip()
        sep = "\n" if cur else ""
        self.links_edit.setPlainText(cur + sep + "\n".join(fresh) + "\n")

    def _clear_input(self) -> None:
        self.links_edit.clear()

    def _update_link_count(self) -> None:
        links = extract_links(self.links_edit.toPlainText())
        self.lbl_count.setText(f"ССЫЛОК: {len(links)}")

    # ------------------------------------------------------------------ #
    # Разведка / Скачивание / Остановка / Повтор
    # ------------------------------------------------------------------ #
    def _start_inspect(self) -> None:
        if self._running:
            return
        links = extract_links(self.links_edit.toPlainText())
        if not links:
            self._show_notice(APP_NAME, "Добавьте хотя бы одну ссылку для проверки.")
            return
        self._jobs = [Job(url=u) for u in links]
        self._populate_table()
        self._launch_engine(self._jobs, mode="inspect")

    def _start_download(self) -> None:
        if self._running:
            return
        links = extract_links(self.links_edit.toPlainText())
        if not links:
            self._show_notice(APP_NAME, "Добавьте хотя бы одну ссылку для скачивания.")
            return

        # Если сразу перед этим делали «Разведку» для того же списка — переиспользуем кэш!
        reuse_inspected = (
            self._mode == "inspect"
            and [j.url for j in self._jobs] == links
            and any(j.status == Status.READY for j in self._jobs)
        )
        if not reuse_inspected:
            self._jobs = [Job(url=u) for u in links]
            self._populate_table()

        self._launch_engine(self._jobs, mode="download")

    def _retry_failed(self) -> None:
        if self._running:
            return
        failed = [j for j in self._jobs if not j.ok and j.status != Status.READY]
        if not failed:
            return
        mode = "inspect" if self._mode == "inspect" else "download"
        self._launch_engine(failed, mode=mode)

    def _launch_engine(self, batch: list[Job], *, mode: str) -> None:
        self._persist_settings()
        target, is_proj = self._target_dir()
        if mode == "download":
            target.mkdir(parents=True, exist_ok=True)

        self._running = True
        self._mode = mode
        self.btn_start.setEnabled(False)
        self.btn_check.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_retry.setEnabled(False)
        self.btn_report.setEnabled(False)

        index_map = {id(j): idx for idx, j in enumerate(self._jobs)}

        def on_update(job: Job) -> None:
            idx = index_map.get(id(job))
            if idx is not None:
                self._signals.job_updated.emit(idx)

        self._engine = Engine(
            base_dir=target,
            on_update=on_update,
            file_workers=self.threads_spin.value(),
            speed_limit_mbps=self.limit_spin.value(),
            media_quality=str(self.quality_combo.currentData() or DEFAULT_MEDIA_QUALITY),
            write_manifest=self.manifest_chk.isChecked(),
            is_project_root=is_proj,
        )

        def worker() -> None:
            assert self._engine is not None
            if mode == "inspect":
                self._engine.inspect(batch)
            else:
                self._engine.run(batch)
            self._signals.batch_finished.emit()

        self._worker_thread = threading.Thread(target=worker, daemon=True)
        self._worker_thread.start()
        self._refresh_summary()

    def _stop_download(self) -> None:
        if self._engine:
            self._engine.stop()
            self.btn_stop.setEnabled(False)
            self.lbl_summary.setText("ОСТАНОВКА ТЕКУЩИХ ОПЕРАЦИЙ…")

    def _on_batch_finished(self) -> None:
        self._running = False
        self.btn_start.setEnabled(True)
        self.btn_check.setEnabled(True)
        self.btn_stop.setEnabled(False)
        has_bad = any(j.status in (Status.FAILED, Status.PARTIAL, Status.CANCELLED) for j in self._jobs)
        self.btn_retry.setEnabled(has_bad)
        self.btn_report.setEnabled(has_bad)
        self._refresh_summary()

    # ------------------------------------------------------------------ #
    # Таблица очереди и сводка
    # ------------------------------------------------------------------ #
    def _populate_table(self) -> None:
        self.table.setRowCount(len(self._jobs))
        for i in range(len(self._jobs)):
            for c in range(5):
                self.table.setItem(i, c, QTableWidgetItem(""))
            self._refresh_row(i)

    def _apply_row_colors(self, row: int) -> None:
        if row < 0 or row >= len(self._jobs):
            return
        j = self._jobs[row]
        p = PALETTES[self._theme]
        status_item = self.table.item(row, 2)
        if not status_item:
            return
        color_hex = {
            Status.DONE: p["text_primary"],
            Status.READY: p["text_primary"],
            Status.DOWNLOADING: p["text_primary"],
            Status.RESOLVING: p["text_secondary"],
            Status.PARTIAL: p["text_secondary"],
            Status.QUEUED: p["text_muted"],
            Status.CANCELLED: p["text_muted"],
            Status.FAILED: p["err_muted"],
        }.get(j.status, p["text_secondary"])
        status_item.setForeground(QColor(color_hex))

    def _refresh_row(self, row: int) -> None:
        if row < 0 or row >= len(self._jobs):
            return
        j = self._jobs[row]
        title = j.project if j.project else j.display_url

        if j.status == Status.READY:
            prog = f"{j.total_files} ф."
            if j.total_bytes:
                prog += f"  {human_size(j.total_bytes)}"
        elif j.total_files:
            prog = f"{j.done_files}/{j.total_files}"
            if j.total_bytes:
                prog += f"  {human_size(j.done_bytes)} / {human_size(j.total_bytes)}"
            elif j.done_bytes:
                prog += f"  {human_size(j.done_bytes)}"
        else:
            prog = "—"

        if j.error:
            detail = j.error
        elif j.current:
            detail = j.current
        elif j.status == Status.READY:
            detail = f"готово к загрузке → {j.dest}" if j.dest else "готово к загрузке"
        elif j.status == Status.DONE:
            detail = f"пропущено (уже на диске): {j.skipped_files}" if j.skipped_files else str(j.dest or "")
        else:
            detail = j.display_url if j.project else ""

        status_text = STATUS_LABELS_RU.get(j.status, j.status)
        values = (j.provider, title, status_text, prog, detail)

        for col, text in enumerate(values):
            item = self.table.item(row, col)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(row, col, item)
            item.setText(text)
            if col == 1:
                item.setToolTip(j.display_url)
            elif col == 4:
                item.setToolTip("\n".join(j.file_errors[:25]) if j.file_errors else detail)

        self._apply_row_colors(row)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        total = len(self._jobs)
        if not total:
            self.progress_bar.setValue(0)
            self.lbl_summary.setText("ГОТОВ К РАБОТЕ")
            return

        if self._mode == "inspect":
            ready = sum(1 for j in self._jobs if j.status == Status.READY)
            bad = sum(1 for j in self._jobs if j.status in (Status.FAILED, Status.CANCELLED))
            checked = ready + bad
            total_bytes = sum(j.total_bytes for j in self._jobs if j.status == Status.READY)
            total_files = sum(j.total_files for j in self._jobs if j.status == Status.READY)
            self.progress_bar.setValue(int(checked * 100 / total))

            parts = [
                f"РАЗВЕДКА: {ready}/{total} OK",
                f"ОШИБОК: {bad}",
                f"ФАЙЛОВ: {total_files}",
                f"ВЕС: {human_size(total_bytes)}",
            ]
            target, _ = self._target_dir()
            free = disk_free_bytes(target)
            if free is not None:
                parts.append(f"СВОБОДНО: {human_size(free)}")
                if total_bytes > free:
                    parts.append("[!] НЕ ХВАТАЕТ МЕСТА НА ДИСКЕ")
            self.lbl_summary.setText("   |   ".join(parts))
            return

        done = sum(1 for j in self._jobs if j.status == Status.DONE)
        bad = sum(1 for j in self._jobs if j.status in (Status.FAILED, Status.PARTIAL))
        finished = sum(1 for j in self._jobs if j.finished)
        total_bytes = sum(j.done_bytes for j in self._jobs)

        self.progress_bar.setValue(int(finished * 100 / total))
        parts = [f"ГОТОВО: {done}/{total}", f"ОШИБОК: {bad}"]
        if total_bytes:
            parts.append(f"СКАЧАНО: {human_size(total_bytes)}")
        if self.limit_spin.value() > 0:
            parts.append(f"ЛИМИТ: {self.limit_spin.value():.1f} МБ/С")
        if not self._running and self._engine and self._engine.manifest_paths:
            parts.append(f"MANIFEST: {len(self._engine.manifest_paths)} Ф.")
        self.lbl_summary.setText("   |   ".join(parts))

    def _open_row_dir(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._jobs):
            dest = self._jobs[row].dest
            if dest and dest.exists():
                try:
                    open_path(dest)
                except SecurityError as exc:
                    self._show_notice(APP_NAME, str(exc), warning=True)

    def _row_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self._jobs):
            return
        j = self._jobs[row]
        menu = QMenu(self)

        act_open = QAction("Открыть папку", self)
        act_open.setEnabled(bool(j.dest and j.dest.exists()))
        act_open.triggered.connect(lambda: j.dest and open_path(j.dest))
        menu.addAction(act_open)

        act_copy = QAction("Копировать исходную ссылку", self)
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(j.url))
        menu.addAction(act_copy)

        if j.file_errors:
            act_err = QAction(f"Ошибки файлов ({len(j.file_errors)})", self)
            act_err.triggered.connect(
                lambda: self._show_notice(
                    f"Ошибки: {j.project or j.display_url}",
                    "\n".join(j.file_errors[:50]),
                    warning=True,
                )
            )
            menu.addAction(act_err)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _export_errors(self) -> None:
        bad = [j for j in self._jobs if not j.ok and j.status != Status.READY]
        if not bad:
            return
        target, _ = self._target_dir()
        target.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить отчёт по нерабочим ссылкам",
            str(target / "broken_links.txt"),
            "Текстовые файлы (*.txt)",
        )
        if not path:
            return
        lines = [f"# {APP_NAME} v{__version__} — отчёт по нерабочим ссылкам", ""]
        for j in bad:
            lines.append(f"# [{j.status}] {j.error}")
            lines.append(j.url)
            for fe in j.file_errors:
                lines.append(f"#   - {fe}")
            lines.append("")
        secure_write_text(Path(path), "\n".join(lines))
        self._show_notice(APP_NAME, f"Отчёт сохранён:\n{path}")

    def closeEvent(self, event) -> None:
        if self._running and self._engine:
            self._engine.stop()
        super().closeEvent(event)


def run_gui() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(make_app_icon())
    win = MainWindow()
    win.show()
    return app.exec()
