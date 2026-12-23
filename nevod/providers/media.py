"""Медиа-провайдер (YouTube, VK Видео, Rutube, Vimeo, Twitch, TikTok, SoundCloud и др.) на базе yt-dlp."""

from __future__ import annotations

import itertools
import shutil
import threading
from pathlib import Path
from urllib.parse import urlparse

import requests

from ..constants import (
    DEFAULT_MEDIA_QUALITY,
    MAX_FILES_PER_JOB,
    MEDIA_QUALITIES,
)
from ..core import (
    Cancelled,
    DownloadedRecord,
    Job,
    LinkError,
    RateLimiter,
    RemoteFile,
    Resolved,
    TransientLinkError,
    sha256_file,
)
from ..security import SecurityError, assert_no_symlinks, resolve_safe_path, safe_name, validate_url
from .base import Provider

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None  # type: ignore[assignment]


class _YtdlpCancelled(Exception):
    pass


class _SilentLogger:
    """Перехватывает сообщения yt-dlp без вывода мусора в консоль."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        self.errors.append(str(msg))


_SITE_LABELS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("youtube.com", "youtu.be", "music.youtube.com"), "YouTube"),
    (("vkvideo.ru", "vk.com"), "VK Видео"),
    (("rutube.ru",), "Rutube"),
    (("dzen.ru",), "Дзен"),
    (("vimeo.com",), "Vimeo"),
    (("twitch.tv",), "Twitch"),
    (("tiktok.com",), "TikTok"),
    (("soundcloud.com",), "SoundCloud"),
    (("dailymotion.com", "dai.ly"), "Dailymotion"),
    (("bilibili.com",), "Bilibili"),
    (("ok.ru",), "OK Видео"),
    (("kinescope.io",), "Kinescope"),
    (("reddit.com", "v.redd.it"), "Reddit"),
    (("x.com", "twitter.com"), "X"),
    (("instagram.com",), "Instagram"),
)

_ALL_HOSTS: tuple[str, ...] = tuple(h for hosts, _ in _SITE_LABELS for h in hosts)

# Для универсальных соцсетей матчим только видео/медиа-разделы
_PATH_FILTERS: dict[str, tuple[str, ...]] = {
    "vk.com": ("/video", "/clip"),
    "dzen.ru": ("/video", "/shorts", "/embed"),
    "ok.ru": ("/video", "/live"),
    "reddit.com": ("/comments/", "/video/"),
    "x.com": ("/status/",),
    "twitter.com": ("/status/",),
    "instagram.com": ("/reel/", "/reels/", "/p/", "/tv/"),
}


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _friendly_ytdlp_error(raw: str) -> Exception:
    low = (raw or "").lower()
    if "429" in low or "too many requests" in low or "confirm you’re not a bot" in low or "confirm you're not a bot" in low:
        return TransientLinkError("площадка временно ограничила запросы (429/антибот) — повторите позже")
    if "timed out" in low or "timeout" in low or "connection reset" in low or "temporarily unavailable" in low:
        return TransientLinkError("временный обрыв соединения с видеосервисом")
    if "private video" in low or "this video is private" in low:
        return LinkError("видео скрыто (приватный доступ)")
    if "sign in to confirm your age" in low or "age-restricted" in low or "age restricted" in low:
        return LinkError("возрастное ограничение (требуется вход в аккаунт)")
    if "not available in your country" in low or "geo-restricted" in low or "blocked it in your country" in low:
        return LinkError("видео недоступно в вашем регионе (геоблок)")
    if "members-only" in low or "join this channel" in low or "requires payment" in low:
        return LinkError("доступ только по платной подписке/спонсорству")
    if "video unavailable" in low or "video is unavailable" in low or "has been removed" in low or "does not exist" in low or "404" in low:
        return LinkError("видео или плейлист удалены / не существуют")
    if "unsupported url" in low:
        return LinkError("ссылка не поддерживается видеозагрузчиком")
    cleaned = raw.replace("ERROR:", "").strip()
    if len(cleaned) > 160:
        cleaned = cleaned[:157] + "…"
    return LinkError(cleaned or "ошибка загрузки медиа")


def _format_opts(quality: str, has_ffmpeg: bool) -> tuple[dict, str, tuple[str, ...]]:
    """Возвращает (yt_dlp_opts, ожидаемое расширение, список расширений для проверки пропуска)."""
    q = quality if quality in MEDIA_QUALITIES else DEFAULT_MEDIA_QUALITY
    if q == "audio":
        if has_ffmpeg:
            return (
                {
                    "format": "bestaudio/best",
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": "192",
                        }
                    ],
                },
                "mp3",
                ("mp3", "m4a", "opus"),
            )
        return (
            {"format": "bestaudio[ext=m4a]/bestaudio/best"},
            "m4a",
            ("m4a", "mp3", "opus", "webm"),
        )

    if q == "1080p":
        fmt = "bv*[height<=1080]+ba/b[height<=1080]/b" if has_ffmpeg else "b[height<=1080][ext=mp4]/b[height<=1080]/b"
    elif q == "720p":
        fmt = "bv*[height<=720]+ba/b[height<=720]/b" if has_ffmpeg else "b[height<=720][ext=mp4]/b[height<=720]/b"
    else:
        fmt = "bv*+ba/b" if has_ffmpeg else "b[ext=mp4]/b"

    opts: dict = {"format": fmt}
    if has_ffmpeg:
        opts["merge_output_format"] = "mp4"
    return opts, "mp4", ("mp4", "mkv", "webm")


def _escape_outtmpl(text: str) -> str:
    """Экранирует % чтобы названия видео не могли выполнить template-инъекцию в yt-dlp."""
    return text.replace("%", "%%")


def _approx_size(info: dict) -> int | None:
    for key in ("filesize", "filesize_approx"):
        val = info.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    return None


class MediaProvider(Provider):
    title = "Видео"
    hosts = _ALL_HOSTS

    def matches(self, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not any(_host_matches(host, h) for h in self.hosts):
            return False
        path_q = (parsed.path + "?" + parsed.query).lower()
        for dom, prefixes in _PATH_FILTERS.items():
            if _host_matches(host, dom):
                return any(p in path_q for p in prefixes)
        return True

    def display_title(self, url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        for hosts, label in _SITE_LABELS:
            if any(_host_matches(host, h) for h in hosts):
                return label
        return self.title

    def resolve(
        self,
        url: str,
        session: requests.Session,
        *,
        allow_private: bool = False,
        media_quality: str = DEFAULT_MEDIA_QUALITY,
    ) -> Resolved:
        if yt_dlp is None:
            raise LinkError("модуль yt-dlp не установлен (pip install yt-dlp)")

        validate_url(url, allow_private=allow_private)
        has_ffmpeg = shutil.which("ffmpeg") is not None
        _, default_ext, skip_exts = _format_opts(media_quality, has_ffmpeg)

        logger = _SilentLogger()
        probe_opts = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "color": "never",
            "extract_flat": "in_playlist",
            "skip_download": True,
            "ignoreerrors": False,
            "enable_file_urls": False,
            "allow_playlist_files": False,
            "nocheckcertificate": False,
            "socket_timeout": 25,
            "playlistend": MAX_FILES_PER_JOB,
            "logger": logger,
        }

        try:
            with yt_dlp.YoutubeDL(probe_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            err_text = logger.errors[-1] if logger.errors else str(exc)
            raise _friendly_ytdlp_error(err_text) from exc

        if not isinstance(info, dict):
            raise LinkError("не удалось получить информацию о видео/плейлисте")

        # Плейлист или канал
        entries = info.get("entries")
        if entries is not None:
            raw_list = [
                e
                for e in itertools.islice(entries, MAX_FILES_PER_JOB + 1)
                if isinstance(e, dict)
            ]
            if not raw_list:
                raise LinkError("плейлист пуст или все видео в нём скрыты")
            if len(raw_list) > MAX_FILES_PER_JOB:
                raise SecurityError(f"превышен лимит видео в одном плейлисте ({MAX_FILES_PER_JOB})")

            playlist_title = safe_name(str(info.get("title") or info.get("id") or "Playlist"))
            pad_w = max(2, len(str(len(raw_list))))
            files: list[RemoteFile] = []

            for idx, entry in enumerate(raw_list, start=1):
                entry_url = self._entry_url(entry, url)
                if not entry_url:
                    continue
                validate_url(entry_url, allow_private=allow_private)
                raw_title = str(entry.get("title") or entry.get("id") or f"video_{idx}")
                stem = safe_name(f"{idx:0{pad_w}d} - {raw_title}", max_bytes=210)
                files.append(
                    self._make_remote_file(
                        entry_url=entry_url,
                        stem=stem,
                        default_ext=default_ext,
                        skip_exts=skip_exts,
                        size=_approx_size(entry),
                        quality=media_quality,
                        allow_private=allow_private,
                    )
                )
            return Resolved(playlist_title, files)

        # Одиночное видео / трек
        raw_title = str(info.get("title") or info.get("id") or "video")
        stem = safe_name(raw_title, max_bytes=210)
        return Resolved(
            None,
            [
                self._make_remote_file(
                    entry_url=url,
                    stem=stem,
                    default_ext=default_ext,
                    skip_exts=skip_exts,
                    size=_approx_size(info),
                    quality=media_quality,
                    allow_private=allow_private,
                )
            ],
        )

    @staticmethod
    def _entry_url(entry: dict, parent_url: str) -> str | None:
        u = entry.get("webpage_url") or entry.get("url")
        if isinstance(u, str) and (u.startswith("http://") or u.startswith("https://")):
            return u
        vid = entry.get("id")
        if isinstance(vid, str) and vid:
            host = (urlparse(parent_url).hostname or "").lower()
            if _host_matches(host, "youtube.com") or _host_matches(host, "youtu.be"):
                return f"https://www.youtube.com/watch?v={vid}"
        return None

    def _make_remote_file(
        self,
        *,
        entry_url: str,
        stem: str,
        default_ext: str,
        skip_exts: tuple[str, ...],
        size: int | None,
        quality: str,
        allow_private: bool,
    ) -> RemoteFile:
        rel_display = f"{stem}.{default_ext}"

        def custom_download(
            project_dir: Path,
            job: Job,
            cancel: threading.Event,
            rate_limiter: RateLimiter | None,
            compute_hash: bool,
        ) -> tuple[str, list[DownloadedRecord]]:
            return self._download_media(
                entry_url=entry_url,
                stem=stem,
                skip_exts=skip_exts,
                quality=quality,
                project_dir=project_dir,
                job=job,
                cancel=cancel,
                rate_limiter=rate_limiter,
                compute_hash=compute_hash,
                allow_private=allow_private,
            )

        return RemoteFile(
            rel_path=rel_display,
            size=size,
            url=entry_url,
            custom_download=custom_download,
        )

    @staticmethod
    def _download_media(
        *,
        entry_url: str,
        stem: str,
        skip_exts: tuple[str, ...],
        quality: str,
        project_dir: Path,
        job: Job,
        cancel: threading.Event,
        rate_limiter: RateLimiter | None,
        compute_hash: bool,
        allow_private: bool,
    ) -> tuple[str, list[DownloadedRecord]]:
        assert yt_dlp is not None
        validate_url(entry_url, allow_private=allow_private)
        project_dir.mkdir(parents=True, exist_ok=True)

        # Проверяем, не скачан ли уже этот файл
        for ext in skip_exts:
            candidate = resolve_safe_path(project_dir, f"{stem}.{ext}")
            if candidate.is_file() and not candidate.is_symlink() and candidate.stat().st_size > 0:
                sz = candidate.stat().st_size
                job.add_bytes(sz)
                digest = sha256_file(candidate) if compute_hash else ""
                return "skip", [DownloadedRecord(candidate.name, candidate, sz, digest, skipped=True)]

        # Безопасный шаблон имени (проверяем путь и экранируем %)
        dummy_target = resolve_safe_path(project_dir, f"{stem}.tmp")
        assert_no_symlinks(project_dir, dummy_target)
        out_tmpl = str(project_dir.resolve() / (_escape_outtmpl(stem) + ".%(ext)s"))

        has_ffmpeg = shutil.which("ffmpeg") is not None
        fmt_opts, default_ext, _ = _format_opts(quality, has_ffmpeg)
        logger = _SilentLogger()

        seen_downloaded: dict[str, int] = {}
        final_paths: list[Path] = []

        def progress_hook(d: dict) -> None:
            if cancel.is_set():
                raise _YtdlpCancelled
            fname = str(d.get("filename") or "")
            status = d.get("status")
            if status == "downloading":
                cur = int(d.get("downloaded_bytes") or 0)
                prev = seen_downloaded.get(fname, 0)
                if cur > prev:
                    delta = cur - prev
                    job.add_bytes(delta)
                    seen_downloaded[fname] = cur
                    if rate_limiter is not None:
                        try:
                            rate_limiter.acquire(delta, cancel)
                        except Cancelled:
                            raise _YtdlpCancelled from None
            elif status == "finished":
                cur = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
                prev = seen_downloaded.get(fname, 0)
                if cur > prev:
                    job.add_bytes(cur - prev)
                    seen_downloaded[fname] = cur
                if fname:
                    final_paths.append(Path(fname))

        def postprocessor_hook(d: dict) -> None:
            if cancel.is_set():
                raise _YtdlpCancelled
            if d.get("status") == "finished":
                fp = (d.get("info_dict") or {}).get("filepath")
                if fp:
                    final_paths.append(Path(fp))

        opts: dict = {
            **fmt_opts,
            "outtmpl": out_tmpl,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "color": "never",
            "enable_file_urls": False,
            "allow_playlist_files": False,
            "nocheckcertificate": False,
            "continuedl": True,
            "retries": 2,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "logger": logger,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([entry_url])
        except _YtdlpCancelled:
            raise Cancelled from None
        except Exception as exc:
            if cancel.is_set():
                raise Cancelled from None
            err_text = logger.errors[-1] if logger.errors else str(exc)
            raise _friendly_ytdlp_error(err_text) from exc

        # Находим итоговый сохранённый файл строго внутри project_dir
        chosen: Path | None = None
        for p in reversed(final_paths):
            if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(project_dir.resolve()):
                chosen = p
                break
        if chosen is None:
            for ext in (*skip_exts, default_ext):
                cand = resolve_safe_path(project_dir, f"{stem}.{ext}")
                if cand.is_file() and not cand.is_symlink():
                    chosen = cand
                    break

        if chosen is None:
            raise LinkError("видео не удалось сохранить на диск")

        sz = chosen.stat().st_size
        digest = sha256_file(chosen) if compute_hash else ""
        rel_name = chosen.resolve().relative_to(project_dir.resolve()).as_posix()
        return "ok", [DownloadedRecord(rel_name, chosen, sz, digest)]
