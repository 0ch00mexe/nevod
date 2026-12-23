"""Ядро Nevod: модели, потоковое скачивание, разведка, лимит скорости, общий пул потоков и манифест."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import unquote, urlparse

import requests

from .constants import (
    APP_NAME,
    APP_SLUG,
    CHUNK_SIZE,
    DEFAULT_MEDIA_QUALITY,
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_RETRIES,
    MEDIA_QUALITIES,
    USER_AGENT,
    __version__,
)
from .junk import JUNK_DIR_NAME, is_junk_file
from .security import (
    SecurityError,
    assert_no_symlinks,
    open_directory_safely,
    redact_url,
    resolve_safe_path,
    safe_extract_zip,
    safe_name,
    safe_request,
    secure_mkdir,
    secure_write_text,
)


# --------------------------------------------------------------------------- #
# Ошибки, потоковый процессор, ограничитель скорости и модели
# --------------------------------------------------------------------------- #
class LinkError(Exception):
    """Ошибка с понятным пользователю текстом."""


class TransientLinkError(LinkError):
    """Временная ошибка облака (429 / таймаут / перегрузка) — подлежит повтору."""


class Cancelled(Exception):
    pass


class StreamProcessor(Protocol):
    """Потоковый обработчик байтов (например, расшифровка AES-CTR + CBC-MAC для MEGA)."""

    def process(self, chunk: bytes) -> bytes: ...
    def finalize(self) -> None: ...


class RateLimiter:
    """Потокобезопасный token-bucket ограничитель общей скорости с изменением на лету."""

    def __init__(self, bytes_per_sec: float = 0.0) -> None:
        self._lock = threading.Lock()
        self._rate = 0.0
        self._capacity = 0.0
        self._tokens = 0.0
        self._last = time.monotonic()
        self.set_rate(bytes_per_sec)

    def set_rate(self, bytes_per_sec: float) -> None:
        rate = max(0.0, float(bytes_per_sec))
        with self._lock:
            self._rate = rate
            self._capacity = max(float(128 * 1024), rate) if rate > 0 else 0.0
            self._tokens = min(self._tokens, self._capacity)
            self._last = time.monotonic()

    @property
    def bytes_per_sec(self) -> float:
        with self._lock:
            return self._rate

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._rate > 0.0

    def chunk_size(self) -> int:
        # 128 КБ: быстро на гигабитных каналах и плавно при включении лимита на лету
        with self._lock:
            rate = self._rate
        if rate <= 0:
            return 128 * 1024
        return max(16 * 1024, min(128 * 1024, int(rate / 4)))

    def acquire(self, n_bytes: int, cancel: threading.Event) -> None:
        if n_bytes <= 0:
            return
        remaining = float(n_bytes)
        while remaining > 0:
            if cancel.is_set():
                raise Cancelled
            with self._lock:
                rate = self._rate
                if rate <= 0.0:
                    return
                now = time.monotonic()
                elapsed = max(0.0, now - self._last)
                self._last = now
                self._tokens = min(self._capacity, self._tokens + elapsed * rate)
                if self._tokens >= remaining:
                    self._tokens -= remaining
                    return
                if self._tokens > 0:
                    remaining -= self._tokens
                    self._tokens = 0.0
                wait_for = min(0.05, remaining / rate)
            cancel.wait(wait_for)


@dataclass
class RemoteFile:
    rel_path: str
    size: int | None = None
    url: str | None = None
    get_url: Callable[[requests.Session], str] | None = None
    name_from_response: bool = False
    extract_zip: bool = False
    expect_file: bool = True
    allow_resume: bool = True
    allowed_hosts: tuple[str, ...] | None = None
    headers: dict[str, str] | None = None
    processor_factory: Callable[[], StreamProcessor] | None = None
    on_error: Callable[[], None] | None = None
    custom_download: Callable[
        [Path, "Job", threading.Event, RateLimiter | None, bool],
        tuple[str, list["DownloadedRecord"]],
    ] | None = None

    def resolve_url(self, session: requests.Session) -> str:
        if self.get_url is not None:
            return self.get_url(session)
        if not self.url:
            raise LinkError("не удалось получить адрес для скачивания файла")
        return self.url


@dataclass
class Resolved:
    project: str | None
    files: list[RemoteFile]


@dataclass
class DownloadedRecord:
    rel_path: str
    abs_path: Path
    size: int
    sha256: str = ""
    skipped: bool = False


class Status:
    QUEUED = "WAIT"
    RESOLVING = "CHECK"
    READY = "READY"
    DOWNLOADING = "RUN"
    DONE = "OK"
    PARTIAL = "PART"
    FAILED = "ERR"
    CANCELLED = "STOP"


STATUS_LABELS_RU = {
    Status.QUEUED: "[WAIT] Очередь",
    Status.RESOLVING: "[CHECK] Проверка",
    Status.READY: "[READY] Проверено",
    Status.DOWNLOADING: "[RUN] Загрузка",
    Status.DONE: "[OK] Готово",
    Status.PARTIAL: "[PART] Частично",
    Status.FAILED: "[ERR] Ошибка",
    Status.CANCELLED: "[STOP] Остановлено",
}


@dataclass
class Job:
    url: str
    provider: str = "—"
    status: str = Status.QUEUED
    project: str | None = None
    dest: Path | None = None
    total_files: int = 0
    done_files: int = 0
    skipped_files: int = 0
    failed_files: int = 0
    junk_files: int = 0
    total_bytes: int = 0
    done_bytes: int = 0
    current: str = ""
    error: str = ""
    file_errors: list[str] = field(default_factory=list)
    junk_items: list[str] = field(default_factory=list)
    junk_dest: Path | None = None
    records: list[DownloadedRecord] = field(default_factory=list)
    _resolved: Resolved | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def display_url(self) -> str:
        return redact_url(self.url)

    @property
    def finished(self) -> bool:
        return self.status in (Status.DONE, Status.PARTIAL, Status.FAILED, Status.CANCELLED)

    @property
    def ok(self) -> bool:
        return self.status == Status.DONE

    def add_bytes(self, n: int) -> None:
        with self._lock:
            self.done_bytes = max(0, self.done_bytes + n)

    def reset(self, *, keep_resolved: bool = False) -> None:
        self.status = Status.QUEUED
        self.done_files = self.skipped_files = self.failed_files = self.junk_files = 0
        self.done_bytes = 0
        self.current = self.error = ""
        self.file_errors = []
        self.junk_items = []
        self.junk_dest = None
        self.records = []
        if not keep_resolved:
            self.total_files = 0
            self.total_bytes = 0
            self._resolved = None


# --------------------------------------------------------------------------- #
# Утилиты
# --------------------------------------------------------------------------- #
URL_RE = re.compile(r"https?://[^\s<>\"'«»]+", re.IGNORECASE)


def extract_links(text: str) -> list[str]:
    """Извлекает уникальные http/https-ссылки из текста (строки с # игнорируются)."""
    seen: dict[str, None] = {}
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        for match in URL_RE.findall(line):
            url = match.rstrip(".,;:!?)]}>")
            seen.setdefault(url, None)
    return list(seen)


def filename_from_response(resp: requests.Response, fallback: str) -> str:
    cd = resp.headers.get("Content-Disposition", "")
    if cd:
        msg = Message()
        msg["content-disposition"] = cd
        name = msg.get_filename()
        if name:
            try:
                name = name.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            return safe_name(unquote(name))
    tail = unquote(urlparse(resp.url).path.rsplit("/", 1)[-1])
    return safe_name(tail or fallback)


def human_size(n: int | None) -> str:
    if n is None:
        return "—"
    if n == 0:
        return "0 Б"
    size = float(n)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if size < 1024 or unit == "ТБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
        size /= 1024
    return str(n)


def disk_free_bytes(path: Path) -> int | None:
    """Возвращает количество свободных байт на разделе, где лежит path (или его ближайший родитель)."""
    probe = path.expanduser()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def default_downloads_dir() -> Path:
    home = Path.home()
    if sys.platform.startswith("linux"):
        try:
            out = subprocess.run(
                ["xdg-user-dir", "DOWNLOAD"],
                capture_output=True,
                text=True,
                timeout=3,
                shell=False,
            ).stdout.strip()
            if out and Path(out) != home and Path(out).is_dir():
                return Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    for name in ("Downloads", "Загрузки"):
        if (home / name).is_dir():
            return home / name
    return home / "Downloads"


def config_dir() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home()))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_SLUG
    secure_mkdir(d)
    return d


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"})
    return s


def open_path(path: Path) -> None:
    open_directory_safely(path)


# --------------------------------------------------------------------------- #
# Привязка ссылка -> папка проекта (хранится с правами 0600, ключи редактируются)
# --------------------------------------------------------------------------- #
class History:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (config_dir() / "history.json")
        self._lock = threading.Lock()
        try:
            self.data: dict[str, dict[str, str]] = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def project_dir(self, base: Path, url: str, project: str, *, persist: bool = True) -> Path:
        with self._lock:
            key = str(base.resolve())
            table = self.data.setdefault(key, {})
            url_key = redact_url(url)
            if url_key in table:
                return resolve_safe_path(base, table[url_key])
            owners = set(table.values())
            base_name = safe_name(project)
            name, idx = base_name, 2
            while name in owners:
                name = f"{base_name} ({idx})"
                idx += 1
            if persist:
                table[url_key] = name
                self._save()
            return resolve_safe_path(base, name)

    def _save(self) -> None:
        try:
            secure_write_text(self.path, json.dumps(self.data, ensure_ascii=False, indent=2))
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Генерация автоманифеста проекта (MANIFEST.txt + SHA256SUMS.txt)
# --------------------------------------------------------------------------- #
def write_project_manifests(
    base_dir: Path,
    jobs: list[Job],
    *,
    is_project_root: bool,
) -> list[Path]:
    """Пишет MANIFEST.txt и SHA256SUMS.txt.

    Если задана общая папка проекта (`is_project_root=True`), создаёт один общий
    манифест в корне проекта. Иначе — кладёт манифест внутрь папки каждой ссылки
    (не засоряя корень ~/Downloads).
    """
    written: list[Path] = []
    if is_project_root:
        written.extend(_write_manifest_bundle(base_dir, jobs))
        return written

    # Группируем по job.dest (для каждой папки проекта — свой манифест)
    grouped: dict[Path, list[Job]] = {}
    for j in jobs:
        if j.dest and j.dest != base_dir and j.dest.is_dir():
            grouped.setdefault(j.dest, []).append(j)
    for dest_dir, group_jobs in grouped.items():
        written.extend(_write_manifest_bundle(dest_dir, group_jobs))
    return written


def _write_manifest_bundle(target_dir: Path, jobs: list[Job]) -> list[Path]:
    if not target_dir.is_dir():
        return []
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    all_records: list[tuple[str, int, str]] = []
    seen_paths: set[str] = set()

    for j in jobs:
        for rec in j.records:
            if not rec.abs_path.is_file():
                continue
            try:
                rel = rec.abs_path.resolve().relative_to(target_dir.resolve()).as_posix()
            except ValueError:
                rel = rec.rel_path
            if rel in seen_paths:
                continue
            seen_paths.add(rel)
            digest = rec.sha256 or sha256_file(rec.abs_path)
            all_records.append((rel, rec.size, digest))

    all_records.sort(key=lambda x: x[0])

    total_bytes = sum(r[1] for r in all_records)
    ok_jobs = sum(1 for j in jobs if j.ok)
    bad_jobs = [j for j in jobs if not j.ok]

    manifest_lines = [
        f"# {APP_NAME} v{__version__} // MANIFEST",
        f"# DATE:   {now}",
        f"# TARGET: {target_dir}",
        f"# LINKS:  {ok_jobs}/{len(jobs)} OK | FAILED: {len(bad_jobs)}",
        f"# FILES:  {len(all_records)} | TOTAL: {human_size(total_bytes)} ({total_bytes} B)",
        "",
        "## SOURCES",
    ]
    for j in jobs:
        extra = f" — {j.error}" if j.error else ""
        manifest_lines.append(f"[{j.status}] ({j.provider}) {j.project or '-'} | {j.display_url}{extra}")

    if all_records:
        manifest_lines.extend(["", "## FILES (SHA-256 | SIZE | PATH)"])
        for rel, size, digest in all_records:
            manifest_lines.append(f"{digest}  {size:>12}  {rel}")

    manifest_path = target_dir / "MANIFEST.txt"
    secure_write_text(manifest_path, "\n".join(manifest_lines) + "\n")
    written = [manifest_path]

    if all_records:
        sums_lines = [f"{digest}  {rel}" for rel, _, digest in all_records]
        sums_path = target_dir / "SHA256SUMS.txt"
        secure_write_text(sums_path, "\n".join(sums_lines) + "\n")
        written.append(sums_path)

    return written


# --------------------------------------------------------------------------- #
# Скачивание одного файла
# --------------------------------------------------------------------------- #
def _friendly(exc: Exception | None) -> str:
    if isinstance(exc, SecurityError):
        return f"блокировка безопасности: {exc}"
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        code = exc.response.status_code
        return {
            401: "требуется авторизация (401)",
            403: "доступ запрещён (403)",
            404: "файл не найден (404)",
            410: "файл удалён (410)",
            429: "слишком много запросов — повторите позже (429)",
            451: "файл заблокирован по требованию закона (451)",
        }.get(code, f"ошибка сервера HTTP {code}")
    if isinstance(exc, requests.SSLError):
        return "ошибка проверки TLS-сертификата сервера"
    if isinstance(exc, requests.ConnectionError):
        return "нет соединения с сервером"
    if isinstance(exc, requests.Timeout):
        return "сервер не отвечает (таймаут)"
    if isinstance(exc, OSError) and not isinstance(exc, requests.RequestException):
        return f"ошибка записи на диск: {exc.strerror or exc}"
    return str(exc) if exc else "неизвестная ошибка"


def _check_html(resp: requests.Response, rf: RemoteFile) -> None:
    ctype = resp.headers.get("Content-Type", "").lower()
    attach = "attachment" in resp.headers.get("Content-Disposition", "").lower()
    if rf.expect_file and "text/html" in ctype and not attach:
        raise LinkError("вместо файла пришла веб-страница (ссылка не прямая или закрыта)")


def download_file(
    session: requests.Session,
    rf: RemoteFile,
    project_dir: Path,
    job: Job,
    cancel: threading.Event,
    *,
    allow_private: bool = False,
    rate_limiter: RateLimiter | None = None,
    compute_hash: bool = False,
) -> tuple[str, list[DownloadedRecord]]:
    """Скачивает один файл. Возвращает ('ok' | 'skip', records)."""
    if rf.custom_download is not None:
        last_err: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            if cancel.is_set():
                raise Cancelled
            try:
                return rf.custom_download(project_dir, job, cancel, rate_limiter, compute_hash)
            except Cancelled:
                raise
            except SecurityError as exc:
                raise LinkError(_friendly(exc)) from exc
            except TransientLinkError as exc:
                last_err = exc
                if attempt < MAX_RETRIES:
                    cancel.wait(min(2**attempt, 8))
            except LinkError:
                raise
            except OSError as exc:
                last_err = exc
                if attempt < MAX_RETRIES:
                    cancel.wait(min(2**attempt, 8))
        raise LinkError(_friendly(last_err))

    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        if cancel.is_set():
            raise Cancelled
        try:
            return _download_once(
                session,
                rf,
                project_dir,
                job,
                cancel,
                allow_private=allow_private,
                rate_limiter=rate_limiter,
                compute_hash=compute_hash,
            )
        except Cancelled:
            raise
        except SecurityError as exc:
            raise LinkError(_friendly(exc)) from exc
        except TransientLinkError as exc:
            last_err = exc
            if rf.on_error:
                rf.on_error()
            if attempt < MAX_RETRIES:
                cancel.wait(min(2**attempt, 8))
        except LinkError:
            raise
        except (requests.RequestException, OSError) as exc:
            last_err = exc
            if rf.on_error:
                rf.on_error()
            if (
                isinstance(exc, requests.HTTPError)
                and exc.response is not None
                and exc.response.status_code in (401, 403, 404, 410, 451)
            ):
                break
            if isinstance(exc, requests.SSLError):
                break
            if attempt < MAX_RETRIES:
                cancel.wait(min(2**attempt, 8))
    raise LinkError(_friendly(last_err))


def _download_once(
    session: requests.Session,
    rf: RemoteFile,
    project_dir: Path,
    job: Job,
    cancel: threading.Event,
    *,
    allow_private: bool = False,
    rate_limiter: RateLimiter | None = None,
    compute_hash: bool = False,
) -> tuple[str, list[DownloadedRecord]]:
    target: Path | None = None
    if not rf.name_from_response and not rf.extract_zip:
        target = resolve_safe_path(project_dir, rf.rel_path)
        if rf.size is not None and target.is_file() and not target.is_symlink() and target.stat().st_size == rf.size:
            job.add_bytes(rf.size)
            digest = sha256_file(target) if compute_hash else ""
            return "skip", [DownloadedRecord(rf.rel_path, target, rf.size, digest, skipped=True)]

    headers: dict[str, str] = dict(rf.headers or {})
    part: Path | None = target.with_name(target.name + ".part") if target else None
    offset = 0
    if rf.allow_resume and part and part.exists() and not part.is_symlink():
        offset = part.stat().st_size
        if offset:
            headers["Range"] = f"bytes={offset}-"
    elif part and part.exists() and not rf.allow_resume:
        part.unlink(missing_ok=True)

    url = rf.resolve_url(session)
    resp = safe_request(
        session,
        "GET",
        url,
        allow_private=allow_private,
        allowed_hosts=rf.allowed_hosts,
        headers=headers,
        stream=True,
        timeout=HTTP_TIMEOUT,
    )
    with resp:
        if resp.status_code == 416 and part:
            part.unlink(missing_ok=True)
            raise requests.ConnectionError("restart")
        resp.raise_for_status()
        _check_html(resp, rf)

        if target is None:
            name = filename_from_response(resp, rf.rel_path)
            if rf.extract_zip:
                project_dir.mkdir(parents=True, exist_ok=True)
                target = resolve_safe_path(project_dir, f".nevod-tmp-{safe_name(name)}")
            else:
                target = resolve_safe_path(project_dir, name)
            part = target.with_name(target.name + ".part")
            offset = 0
            length = resp.headers.get("Content-Length")
            if (
                not rf.extract_zip
                and length
                and length.isdigit()
                and target.is_file()
                and not target.is_symlink()
                and target.stat().st_size == int(length)
            ):
                sz = int(length)
                job.add_bytes(sz)
                digest = sha256_file(target) if compute_hash else ""
                return "skip", [DownloadedRecord(name, target, sz, digest, skipped=True)]

        assert part is not None
        assert_no_symlinks(project_dir, target)
        assert_no_symlinks(project_dir, part)

        if offset and resp.status_code != 206:
            offset = 0
        if offset:
            job.add_bytes(offset)

        processor = rf.processor_factory() if rf.processor_factory else None
        hasher = hashlib.sha256() if (compute_hash and offset == 0 and not rf.extract_zip) else None
        target.parent.mkdir(parents=True, exist_ok=True)
        assert_no_symlinks(project_dir, target)

        chunk_sz = rate_limiter.chunk_size() if rate_limiter else CHUNK_SIZE
        mode = "ab" if offset else "wb"
        written = 0
        try:
            with open(part, mode) as fh:
                for chunk in resp.iter_content(chunk_sz):
                    if cancel.is_set():
                        raise Cancelled
                    if not chunk:
                        continue
                    if rate_limiter:
                        rate_limiter.acquire(len(chunk), cancel)
                    out_chunk = processor.process(chunk) if processor else chunk
                    fh.write(out_chunk)
                    if hasher:
                        hasher.update(out_chunk)
                    written += len(out_chunk)
                    job.add_bytes(len(out_chunk))
            if processor:
                processor.finalize()
        except BaseException:
            job.add_bytes(-(written + offset))
            if processor:
                part.unlink(missing_ok=True)
            raise

    final_size = part.stat().st_size
    expected = rf.size
    if expected is not None and final_size != expected:
        job.add_bytes(-final_size)
        if final_size > expected or not rf.allow_resume:
            part.unlink(missing_ok=True)
        raise requests.ConnectionError(f"файл скачался не полностью ({final_size} из {expected})")

    if rf.extract_zip:
        try:
            safe_extract_zip(part, project_dir)
        finally:
            part.unlink(missing_ok=True)
        records: list[DownloadedRecord] = []
        if compute_hash:
            for p in sorted(project_dir.rglob("*")):
                if p.is_file() and not p.is_symlink():
                    rel = p.relative_to(project_dir).as_posix()
                    records.append(DownloadedRecord(rel, p, p.stat().st_size, sha256_file(p)))
        return "ok", records

    assert_no_symlinks(project_dir, target)
    part.replace(target)
    digest = hasher.hexdigest() if hasher else (sha256_file(target) if compute_hash else "")
    rel_name = target.relative_to(project_dir.resolve()).as_posix()
    return "ok", [DownloadedRecord(rel_name, target, final_size, digest)]


# --------------------------------------------------------------------------- #
# Движок очереди (Разведка + Единый глобальный пул потоков + Манифест)
# --------------------------------------------------------------------------- #
class Engine:
    def __init__(
        self,
        base_dir: Path,
        on_update: Callable[[Job], None] | None = None,
        file_workers: int = 3,
        *,
        link_workers: int | None = None,
        speed_limit_mbps: float = 0.0,
        media_quality: str = DEFAULT_MEDIA_QUALITY,
        quarantine_junk: bool = False,
        write_manifest: bool = False,
        is_project_root: bool = False,
        allow_private: bool = False,
        history: History | None = None,
    ) -> None:
        from .providers import find_provider

        self._find = find_provider
        self.base_dir = base_dir
        self.on_update = on_update or (lambda job: None)
        self.file_workers = max(1, min(file_workers, 8))
        # Для разведки/разбора ссылок — параллельно до 4 потоков
        self.resolve_workers = max(1, min(link_workers if link_workers is not None else self.file_workers, 4))
        self.rate_limiter = RateLimiter(speed_limit_mbps * 1024 * 1024 if speed_limit_mbps > 0 else 0.0)
        self.media_quality = media_quality if media_quality in MEDIA_QUALITIES else DEFAULT_MEDIA_QUALITY
        self.quarantine_junk = bool(quarantine_junk)
        self.write_manifest = write_manifest
        self.is_project_root = is_project_root
        self.allow_private = allow_private
        self.cancel = threading.Event()
        self.history = history or History()
        self.manifest_paths: list[Path] = []

    def stop(self) -> None:
        self.cancel.set()

    def set_speed_limit(self, mbps: float) -> None:
        """Меняет общий лимит скорости (МБ/с) на лету прямо во время активной загрузки."""
        self.rate_limiter.set_rate(mbps * 1024 * 1024 if mbps > 0 else 0.0)

    # -- Режим «Разведка» (проверка без скачивания) --
    def inspect(self, jobs: list[Job]) -> None:
        self.cancel.clear()
        with ThreadPoolExecutor(self.resolve_workers, thread_name_prefix="nevod-check") as pool:
            list(pool.map(lambda j: self._resolve_job(j, persist_history=False), jobs))

    # -- Основной запуск скачивания с единым глобальным пулом потоков --
    def run(self, jobs: list[Job]) -> None:
        self.cancel.clear()
        self.manifest_paths = []

        # 1. Разбираем ссылки (кэшированные после «Разведки» переиспользуются мгновенно)
        to_resolve: list[Job] = []
        for j in jobs:
            if j._resolved is not None and j.status == Status.READY:
                # Фиксируем папку назначения в истории перед стартом
                j.reset(keep_resolved=True)
                if j._resolved.project:
                    j.project = safe_name(j._resolved.project)
                    j.dest = self.history.project_dir(self.base_dir, j.url, j._resolved.project, persist=True)
                else:
                    j.dest = self.base_dir
                j.status = Status.DOWNLOADING
                self.on_update(j)
            else:
                to_resolve.append(j)

        if to_resolve:
            with ThreadPoolExecutor(self.resolve_workers, thread_name_prefix="nevod-resolve") as rpool:
                list(rpool.map(lambda j: self._resolve_job(j, persist_history=True, for_download=True), to_resolve))

        ready_jobs = [j for j in jobs if j._resolved is not None and j.status == Status.DOWNLOADING]
        if not ready_jobs:
            return

        # 2. Единый глобальный пул скачивания файлов для всех ссылок сразу
        stop_ticker = threading.Event()

        def ticker() -> None:
            while not stop_ticker.wait(0.25):
                for rj in ready_jobs:
                    if rj.status == Status.DOWNLOADING:
                        self.on_update(rj)

        threading.Thread(target=ticker, daemon=True).start()

        tls_local = threading.local()
        created_sessions: list[requests.Session] = []
        sess_lock = threading.Lock()

        def worker_session() -> requests.Session:
            s = getattr(tls_local, "session", None)
            if s is None:
                s = new_session()
                tls_local.session = s
                with sess_lock:
                    created_sessions.append(s)
            else:
                # Очищаем cookies между задачами, чтобы они не утекали между разными ссылками
                s.cookies.clear()
            return s

        remaining_per_job: dict[int, int] = {id(j): len(j._resolved.files) for j in ready_jobs if j._resolved}
        tasks: list[tuple[Job, RemoteFile]] = [
            (j, rf) for j in ready_jobs if j._resolved for rf in j._resolved.files
        ]

        def download_task(item: tuple[Job, RemoteFile]) -> None:
            job, rf = item
            if self.cancel.is_set():
                return
            assert job.dest is not None
            job.current = rf.rel_path

            junk_reason = is_junk_file(rf.rel_path, rf.size) if self.quarantine_junk else None
            if junk_reason is not None:
                q_root = resolve_safe_path(self.base_dir, JUNK_DIR_NAME)
                target_dir = resolve_safe_path(q_root, job.project) if job.project else q_root
            else:
                target_dir = job.dest

            try:
                res, recs = download_file(
                    worker_session(),
                    rf,
                    target_dir,
                    job,
                    self.cancel,
                    allow_private=self.allow_private,
                    rate_limiter=self.rate_limiter,
                    compute_hash=self.write_manifest and junk_reason is None,
                )
                with job._lock:
                    job.done_files += 1
                    job.skipped_files += int(res == "skip")
                    if junk_reason is not None:
                        job.junk_files += 1
                        job.junk_dest = target_dir
                        job.junk_items.append(f"{rf.rel_path}  [{junk_reason}]")
                    else:
                        job.records.extend(recs)
            except Cancelled:
                pass
            except LinkError as exc:
                with job._lock:
                    job.failed_files += 1
                    job.file_errors.append(f"{rf.rel_path}: {exc}")
            finally:
                with job._lock:
                    remaining_per_job[id(job)] -= 1
                    is_last = remaining_per_job[id(job)] == 0
                if is_last and not self.cancel.is_set():
                    self._finalize_job(job)

        try:
            with ThreadPoolExecutor(self.file_workers, thread_name_prefix="nevod-file") as pool:
                list(pool.map(download_task, tasks))
        finally:
            stop_ticker.set()
            for s in created_sessions:
                s.close()

        for j in ready_jobs:
            if not j.finished:
                self._finalize_job(j)

        if self.write_manifest and not self.cancel.is_set():
            self.manifest_paths = write_project_manifests(
                self.base_dir, jobs, is_project_root=self.is_project_root
            )

    def _resolve_job(self, job: Job, *, persist_history: bool, for_download: bool = False) -> None:
        if self.cancel.is_set():
            job.status = Status.CANCELLED
            self.on_update(job)
            return
        job.reset()
        provider = self._find(job.url)
        job.provider = provider.display_title(job.url)
        job.status = Status.RESOLVING
        self.on_update(job)

        session = new_session()
        try:
            # Передаём media_quality только тем провайдерам, которые его принимают (или через базовый интерфейс)
            try:
                resolved = provider.resolve(
                    job.url, session, allow_private=self.allow_private, media_quality=self.media_quality
                )
            except TypeError:
                resolved = provider.resolve(job.url, session, allow_private=self.allow_private)
            if not resolved.files:
                raise LinkError("по ссылке пусто — нет ни одного файла")
            if len(resolved.files) > MAX_FILES_PER_JOB:
                raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")

            job._resolved = resolved
            if resolved.project:
                job.project = safe_name(resolved.project)
                job.dest = self.history.project_dir(self.base_dir, job.url, resolved.project, persist=persist_history)
            else:
                job.dest = self.base_dir

            job.total_files = len(resolved.files)
            job.total_bytes = sum(f.size or 0 for f in resolved.files)
            if self.quarantine_junk and not for_download:
                for f in resolved.files:
                    reason = is_junk_file(f.rel_path, f.size)
                    if reason is not None:
                        job.junk_files += 1
                        job.junk_items.append(f"{f.rel_path}  [{reason}]")
            job.status = Status.DOWNLOADING if for_download else Status.READY
        except Cancelled:
            job.status = Status.CANCELLED
        except SecurityError as exc:
            job.status, job.error = Status.FAILED, _friendly(exc)
        except LinkError as exc:
            job.status, job.error = Status.FAILED, str(exc)
        except requests.RequestException as exc:
            job.status, job.error = Status.FAILED, _friendly(exc)
        except Exception as exc:
            job.status, job.error = Status.FAILED, f"внутренняя ошибка: {type(exc).__name__}: {exc}"
        finally:
            session.close()
            self.on_update(job)

    def _finalize_job(self, job: Job) -> None:
        job.current = ""
        if self.cancel.is_set() and (job.done_files + job.failed_files) < job.total_files:
            job.status = Status.CANCELLED
        elif job.failed_files == 0:
            job.status = Status.DONE
            job._resolved = None
        elif job.done_files == 0:
            job.status = Status.FAILED
            job.error = (
                job.file_errors[0].split(": ", 1)[-1]
                if len(job.file_errors) == 1
                else f"ни один файл не скачался ({job.file_errors[0]})"
            )
            job._resolved = None
        else:
            job.status = Status.PARTIAL
            job.error = f"не скачалось файлов: {job.failed_files}"
            job._resolved = None
        self.on_update(job)
