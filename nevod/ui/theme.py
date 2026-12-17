"""Дизайн-система 0ch00mexe для Qt (матовый монохром: Dark / Light)."""

from __future__ import annotations

PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "bg_canvas": "#131416",
        "bg_surface": "#181A1D",
        "bg_elevated": "#1E2024",
        "bg_subtle": "#15171A",
        "border_subtle": "#222428",
        "border_default": "#2B2E33",
        "border_strong": "#454952",
        "text_primary": "#F2F2F4",
        "text_secondary": "#A1A5AE",
        "text_muted": "#686C74",
        "accent_bg": "#F2F2F4",
        "accent_fg": "#131416",
        "accent_hover": "#D9DCE1",
        "err_muted": "#C97A7A",
    },
    "light": {
        "bg_canvas": "#F7F7F8",
        "bg_surface": "#FFFFFF",
        "bg_elevated": "#EFEFF1",
        "bg_subtle": "#F2F3F5",
        "border_subtle": "#E4E6EA",
        "border_default": "#D5D8DE",
        "border_strong": "#131416",
        "text_primary": "#131416",
        "text_secondary": "#4E525A",
        "text_muted": "#767A82",
        "accent_bg": "#131416",
        "accent_fg": "#F7F7F8",
        "accent_hover": "#2A2D32",
        "err_muted": "#8C3B3B",
    },
}

MONO_STACK = '"JetBrains Mono", "IBM Plex Mono", "SF Mono", "Menlo", "Consolas", monospace'
SANS_STACK = '"Inter", "Onest", "Segoe UI", -apple-system, sans-serif'


def build_stylesheet(theme_name: str = "dark") -> str:
    p = PALETTES.get(theme_name, PALETTES["dark"])
    return f"""
QMainWindow, QWidget#CentralRoot {{
    background-color: {p['bg_canvas']};
    color: {p['text_primary']};
    font-family: {SANS_STACK};
    font-size: 13px;
}}

/* Терминальный верхний статус-бар */
QFrame#TopBar {{
    background-color: {p['bg_subtle']};
    border-bottom: 1px solid {p['border_subtle']};
}}
QLabel#TopPath {{
    font-family: {MONO_STACK};
    font-size: 13px;
    font-weight: 600;
    color: {p['text_primary']};
    letter-spacing: 0.02em;
}}
QLabel#TopMeta {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_muted']};
    letter-spacing: 0.12em;
}}
QLabel#DotPrimary {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_primary']};
}}
QLabel#DotMuted {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_muted']};
}}

/* Заголовки секций: 01 // РАЗДЕЛ */
QLabel[role="section"] {{
    font-family: {MONO_STACK};
    font-size: 11px;
    font-weight: 600;
    color: {p['text_muted']};
    letter-spacing: 0.14em;
}}
QFrame[role="rule"] {{
    background-color: {p['border_subtle']};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QLabel[role="field-label"] {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_secondary']};
    letter-spacing: 0.08em;
}}
QLabel[role="meta"] {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_muted']};
    letter-spacing: 0.06em;
}}

/* Поля ввода */
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {{
    background-color: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border_default']};
    border-radius: 4px;
    padding: 6px 10px;
    font-family: {MONO_STACK};
    font-size: 12px;
    selection-background-color: {p['accent_bg']};
    selection-color: {p['accent_fg']};
}}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border: 1px solid {p['border_strong']};
}}
QSpinBox, QDoubleSpinBox {{
    padding: 5px 8px;
    min-width: 72px;
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    background-color: {p['bg_subtle']};
    border-left: 1px solid {p['border_subtle']};
    width: 18px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {p['bg_elevated']};
}}

/* Монохромный комбобокс */
QComboBox {{
    background-color: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border_default']};
    border-radius: 4px;
    padding: 5px 24px 5px 10px;
    font-family: {MONO_STACK};
    font-size: 11px;
    min-width: 82px;
}}
QComboBox:hover, QComboBox:focus {{
    border-color: {p['border_strong']};
}}
QComboBox::drop-down {{
    border: none;
    border-left: 1px solid {p['border_subtle']};
    background-color: {p['bg_subtle']};
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: {p['bg_elevated']};
    color: {p['text_primary']};
    border: 1px solid {p['border_default']};
    selection-background-color: {p['accent_bg']};
    selection-color: {p['accent_fg']};
    font-family: {MONO_STACK};
    font-size: 11px;
    outline: none;
}}

/* Монохромный чекбокс */
QCheckBox {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_secondary']};
    letter-spacing: 0.06em;
    spacing: 8px;
}}
QCheckBox:hover {{
    color: {p['text_primary']};
}}
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border-radius: 2px;
    border: 1px solid {p['border_default']};
    background-color: {p['bg_surface']};
}}
QCheckBox::indicator:hover {{
    border-color: {p['border_strong']};
}}
QCheckBox::indicator:checked {{
    border: 1px solid {p['accent_bg']};
    background-color: {p['accent_bg']};
}}

/* Кнопки: Primary (инверсия) и Secondary */
QPushButton {{
    background-color: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border_default']};
    border-radius: 4px;
    padding: 6px 12px;
    font-family: {MONO_STACK};
    font-size: 11px;
    font-weight: 500;
    letter-spacing: 0.06em;
}}
QPushButton:hover {{
    background-color: {p['bg_elevated']};
    border-color: {p['border_strong']};
}}
QPushButton:pressed {{
    background-color: {p['bg_subtle']};
}}
QPushButton:disabled {{
    color: {p['text_muted']};
    border-color: {p['border_subtle']};
    background-color: {p['bg_subtle']};
}}

QPushButton#PrimaryBtn {{
    background-color: {p['accent_bg']};
    color: {p['accent_fg']};
    border: 1px solid {p['accent_bg']};
    font-weight: 700;
    padding: 7px 18px;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: {p['accent_hover']};
    border-color: {p['accent_hover']};
}}
QPushButton#PrimaryBtn:disabled {{
    background-color: {p['bg_elevated']};
    color: {p['text_muted']};
    border-color: {p['border_subtle']};
}}

QPushButton#ThemeBtn {{
    background-color: transparent;
    border: 1px solid {p['border_default']};
    color: {p['text_secondary']};
    padding: 3px 9px;
    font-size: 10px;
}}
QPushButton#ThemeBtn:hover {{
    border-color: {p['border_strong']};
    color: {p['text_primary']};
}}

/* Таблица очереди */
QTableWidget {{
    background-color: {p['bg_surface']};
    alternate-background-color: {p['bg_subtle']};
    color: {p['text_primary']};
    border: 1px solid {p['border_default']};
    border-radius: 4px;
    gridline-color: {p['border_subtle']};
    font-family: {MONO_STACK};
    font-size: 12px;
    selection-background-color: {p['bg_elevated']};
    selection-color: {p['text_primary']};
    outline: none;
}}
QTableWidget::item {{
    padding: 6px 8px;
    border: none;
}}
QHeaderView::section {{
    background-color: {p['bg_subtle']};
    color: {p['text_muted']};
    border: none;
    border-bottom: 1px solid {p['border_default']};
    border-right: 1px solid {p['border_subtle']};
    padding: 6px 8px;
    font-family: {MONO_STACK};
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.12em;
    text-align: left;
}}

/* Плоский прогресс-бар 4px */
QProgressBar {{
    background-color: {p['border_subtle']};
    border: none;
    border-radius: 2px;
    min-height: 4px;
    max-height: 4px;
}}
QProgressBar::chunk {{
    background-color: {p['text_primary']};
    border-radius: 2px;
}}

/* Сплиттер */
QSplitter::handle {{
    background-color: {p['bg_canvas']};
    height: 10px;
}}

/* Футер */
QFrame#FooterBar {{
    background-color: {p['bg_subtle']};
    border-top: 1px solid {p['border_subtle']};
}}
QLabel#SummaryLabel {{
    font-family: {MONO_STACK};
    font-size: 11px;
    color: {p['text_secondary']};
    letter-spacing: 0.05em;
}}

/* Контекстное меню и диалоги */
QMenu {{
    background-color: {p['bg_elevated']};
    color: {p['text_primary']};
    border: 1px solid {p['border_default']};
    padding: 4px;
    font-family: {MONO_STACK};
    font-size: 11px;
}}
QMenu::item {{
    padding: 6px 14px;
    border-radius: 3px;
}}
QMenu::item:selected {{
    background-color: {p['accent_bg']};
    color: {p['accent_fg']};
}}
QMenu::item:disabled {{
    color: {p['text_muted']};
}}
QMessageBox {{
    background-color: {p['bg_surface']};
    color: {p['text_primary']};
}}
QMessageBox QLabel {{
    color: {p['text_primary']};
    font-family: {SANS_STACK};
    font-size: 13px;
}}

/* Скроллбары */
QScrollBar:vertical {{
    background: {p['bg_surface']};
    width: 8px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {p['border_default']};
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: {p['border_strong']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: {p['bg_surface']};
    height: 8px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {p['border_default']};
    border-radius: 3px;
    min-width: 24px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
"""
