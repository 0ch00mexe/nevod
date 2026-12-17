"""Константы, лимиты безопасности и доверенные домены сервисов."""

from __future__ import annotations

__version__ = "1.2.0"
APP_NAME = "Nevod"
APP_SLUG = "nevod"
APP_TITLE_RU = "Невод"
APP_AUTHOR = "0ch00mexe"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/134.0.0.0 Safari/537.36 {APP_NAME}/{__version__}"
)

# Сетевые параметры
CHUNK_SIZE = 256 * 1024               # 256 КБ
HTTP_TIMEOUT = (15, 60)               # (connect, read) секунд
MAX_RETRIES = 3
MAX_REDIRECTS = 10
MAX_METADATA_BYTES = 16 * 1024 * 1024 # 16 МБ потолок для JSON/HTML метаданных
MAX_IMPORT_FILE_BYTES = 10 * 1024 * 1024  # 10 МБ потолок для импорта .txt со ссылками

# Лимиты структуры и распаковки (защита от DoS / zip-бомб)
MAX_FOLDER_DEPTH = 32
MAX_FILES_PER_JOB = 50_000
MAX_ZIP_ENTRIES = 50_000
MAX_ZIP_UNCOMPRESSED_BYTES = 20 * 1024 * 1024 * 1024  # 20 ГБ
MAX_ZIP_RATIO = 100.0
ZIP_RATIO_CHECK_THRESHOLD = 50 * 1024 * 1024          # 50 МБ

# Доверенные домены для CDN/редиректов провайдеров
MAILRU_ALLOWED_HOSTS = ("cloud.mail.ru", "datacloudmail.ru")
YANDEX_ALLOWED_HOSTS = (
    "yandex.net",
    "yandex.ru",
    "yandex.com",
    "yandex.by",
    "yandex.kz",
    "yadi.sk",
    "storage.yandexcloud.net",
)
GDRIVE_ALLOWED_HOSTS = (
    "drive.google.com",
    "docs.google.com",
    "drive.usercontent.google.com",
    "googleusercontent.com",
    "googlevideo.com",
    "googleapis.com",
)
DROPBOX_ALLOWED_HOSTS = (
    "dropbox.com",
    "dropboxusercontent.com",
    "dropboxstatic.com",
)
MEGA_ALLOWED_HOSTS = (
    "mega.co.nz",
    "mega.nz",
    "mega.io",
)
WETRANSFER_ALLOWED_HOSTS = (
    "wetransfer.com",
    "we.tl",
    "wetransfer.net",
    "amazonaws.com",
    "cloudfront.net",
)
MEDIAFIRE_ALLOWED_HOSTS = (
    "mediafire.com",
)
PIXELDRAIN_ALLOWED_HOSTS = (
    "pixeldrain.com",
)
GOFILE_ALLOWED_HOSTS = (
    "gofile.io",
)
GITHUB_ALLOWED_HOSTS = (
    "github.com",
    "api.github.com",
    "githubusercontent.com",
)

# Пресеты качества для видео/аудио провайдера (yt-dlp)
MEDIA_QUALITIES = ("best", "1080p", "720p", "audio")
DEFAULT_MEDIA_QUALITY = "best"
