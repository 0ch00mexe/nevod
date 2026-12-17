"""Безопасный классификатор рекламного и системного мусора («тройной замок»).

Принцип нулевых ложных срабатываний:
- НИКОГДА не помечает видео, аудио, фото, архивы, таблицы, презентации, исходники и файлы >= 2 МБ;
- НИКОГДА не ориентируется только на тег-префикс ([SW.BAND], [SLIV.ONE] и т.п.),
  так как префикс встречается и на реальных уроках;
- срабатывает только по строгому сочетанию: расширение + лимит размера + явный признак.
"""

from __future__ import annotations

from pathlib import Path

JUNK_DIR_NAME = "_мусор"

_MAX_SHORTCUT_BYTES = 8 * 1024          # 8 КБ для .url / .webloc / .website
_MAX_OS_JUNK_BYTES = 1 * 1024 * 1024    # 1 МБ для .DS_Store / Thumbs.db
_MAX_PROMO_DOC_BYTES = 2 * 1024 * 1024  # 2 МБ потолок для рекламных памяток

_OS_JUNK_NAMES = {
    ".ds_store",
    "thumbs.db",
    "ehthumbs.db",
    "desktop.ini",
}

_SHORTCUT_EXTS = {
    ".url",
    ".webloc",
    ".website",
}

_PROMO_DOC_EXTS = {
    ".txt",
    ".docx",
    ".doc",
    ".rtf",
    ".html",
    ".htm",
    ".pdf",
}

# Только однозначные рекламные фразы (никогда не совпадают с названиями реальных уроков)
_PROMO_PHRASES = (
    "прочти перед изучением",
    "прочитай перед изучением",
    "прочесть перед изучением",
    "курсов ждут тебя",
    "качай редкие курсы",
    "скачать больше курсов",
    "еще больше курсов",
    "ещё больше курсов",
    "бесплатные курсы",
    "бесплатных курсов",
    "доступ ко всем курсам",
    "все курсы тут",
    "сливы курсов",
    "наш телеграмм",
    "наш telegram",
    "наш канал в telegram",
    "зеркало сайта",
    "как увеличить скорость скачивания",
)


def is_junk_file(rel_path: str, size: int | None = None) -> str | None:
    """Возвращает короткую причину, если файл — явный мусор, иначе None."""
    normalized = (rel_path or "").replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return None

    low_parts = [p.lower() for p in parts]
    name = parts[-1]
    low_name = name.lower()
    ext = Path(name).suffix.lower()

    # 1. Служебные папки/файлы ОС (__MACOSX, .DS_Store, Thumbs.db, desktop.ini)
    if "__macosx" in low_parts:
        if size is None or size <= _MAX_OS_JUNK_BYTES:
            return "служебная папка macOS (__MACOSX)"
    if low_name in _OS_JUNK_NAMES or low_name.startswith("._"):
        if size is None or size <= _MAX_OS_JUNK_BYTES:
            return "системный мусор ОС"

    # 2. Интернет-ярлыки (.url / .webloc / .website) малого размера
    if ext in _SHORTCUT_EXTS:
        if size is None or size <= _MAX_SHORTCUT_BYTES:
            return "интернет-ярлык"
        return None

    # 3. Рекламные памятки (строго: текстовое расширение + размер < 2 МБ + точная фраза)
    if ext in _PROMO_DOC_EXTS:
        if size is not None and size >= _MAX_PROMO_DOC_BYTES:
            return None
        if any(phrase in low_name for phrase in _PROMO_PHRASES):
            return "рекламная памятка"

    return None
