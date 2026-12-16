"""Ядро Nevod: модели, потоковое скачивание с проверкой безопасности и движок очереди."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import unquote, urlparse

import requests

from .constants import (
    APP_SLUG,
    CHUNK_SIZE,
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_RETRIES,
    USER_AGENT,
)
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
# Ошибки, потоковый процессор и модели
# --------------------------------------------------------------------------- #
class LinkError(Exception):
    """Ошибка с понятным пользователю текстом."""


class Cancelled(Exception):
    pass


class StreamProcessor(Protocol):
    """Потоковый обработчик байтов (например, расшифровка AES-CTR + CBC-MAC для MEGA)."""

    def process(self, chunk: bytes) -> bytes: ...
    def finalize(self) -> None: ...


@dataclass
class RemoteFile:
    rel_path: str
    size: int | None = None
    url: str | None = None
    get_url: Callable[[], str] | None = None
    name_from_response: bool = False
    extract_zip: bool = False
    expect_file: bool = True
    allow_resume: bool = True
    allowed_hosts: tuple[str, ...] | None = None
    processor_factory: Callable[[], StreamProcessor] | None = None

    def resolve_url(self) -> str:
        if self.get_url is not None:
            return self.get_url()
        if not self.url:
            raise LinkError("не удалось получить адрес для скачивания файла")
        return self.url


@dataclass
class Resolved:
    project: str | None
    files: list[RemoteFile]


class Status:
    QUEUED = "WAIT"
    RESOLVING = "CHECK"
    DOWNLOADING = "RUN"
    DONE = "OK"
    PARTIAL = "PART"
    FAILED = "ERR"
    CANCELLED = "STOP"


STATUS_LABELS_RU = {
    Status.QUEUED: "[WAIT] Очередь",
    Status.RESOLVING: "[CHECK] Проверка",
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
    total_bytes: int = 0
    done_bytes: int = 0
    current: str = ""
    error: str = ""
    file_errors: list[str] = field(default_factory=list)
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

    def reset(self) -> None:
        self.status = Status.QUEUED
        self.total_files = self.done_files = self.skipped_files = self.failed_files = 0
        self.total_bytes = self.done_bytes = 0
        self.current = self.error = ""
        self.file_errors = []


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

    def project_dir(self, base: Path, url: str, project: str) -> Path:
        with self._lock:
            key = str(base.resolve())
            table = self.data.setdefault(key, {})
            # Храним редактированный ключ (без #key у MEGA и query-токенов), чтобы не писать секреты на диск
            url_key = redact_url(url)
            if url_key in table:
                return resolve_safe_path(base, table[url_key])
            owners = set(table.values())
            base_name = safe_name(project)
            name, idx = base_name, 2
            while name in owners:
                name = f"{base_name} ({idx})"
                idx += 1
            table[url_key] = name
            self._save()
            return resolve_safe_path(base, name)

    def _save(self) -> None:
        try:
            secure_write_text(self.path, json.dumps(self.data, ensure_ascii=False, indent=2))
        except OSError:
            pass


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
) -> str:
    """Скачивает один файл. Возвращает 'ok' | 'skip'. Бросает LinkError / Cancelled."""
    last_err: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        if cancel.is_set():
            raise Cancelled
        try:
            return _download_once(
                session, rf, project_dir, job, cancel, allow_private=allow_private
            )
        except Cancelled:
            raise
        except SecurityError as exc:
            raise LinkError(_friendly(exc)) from exc
        except LinkError:
            raise
        except (requests.RequestException, OSError) as exc:
            last_err = exc
            if (
                isinstance(exc, requests.HTTPError)
                and exc.response is not None
                and exc.response.status_code in (401, 403, 404, 410, 451)
            ):
                break
            if isinstance(exc, requests.SSLError):
                break
            time.sleep(min(2**attempt, 8))
    raise LinkError(_friendly(last_err))


def _download_once(
    session: requests.Session,
    rf: RemoteFile,
    project_dir: Path,
    job: Job,
    cancel: threading.Event,
    *,
    allow_private: bool = False,
) -> str:
    target: Path | None = None
    if not rf.name_from_response and not rf.extract_zip:
        target = resolve_safe_path(project_dir, rf.rel_path)
        if rf.size is not None and target.is_file() and not target.is_symlink() and target.stat().st_size == rf.size:
            job.add_bytes(rf.size)
            return "skip"

    headers: dict[str, str] = {}
    part: Path | None = target.with_name(target.name + ".part") if target else None
    offset = 0
    if rf.allow_resume and part and part.exists() and not part.is_symlink():
        offset = part.stat().st_size
        if offset:
            headers["Range"] = f"bytes={offset}-"
    elif part and part.exists() and not rf.allow_resume:
        part.unlink(missing_ok=True)

    url = rf.resolve_url()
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
                job.add_bytes(int(length))
                return "skip"

        assert part is not None
        assert_no_symlinks(project_dir, target)
        assert_no_symlinks(project_dir, part)

        if offset and resp.status_code != 206:
            offset = 0
        if offset:
            job.add_bytes(offset)

        processor = rf.processor_factory() if rf.processor_factory else None
        target.parent.mkdir(parents=True, exist_ok=True)
        assert_no_symlinks(project_dir, target)

        mode = "ab" if offset else "wb"
        written = 0
        try:
            with open(part, mode) as fh:
                for chunk in resp.iter_content(CHUNK_SIZE):
                    if cancel.is_set():
                        raise Cancelled
                    if not chunk:
                        continue
                    out_chunk = processor.process(chunk) if processor else chunk
                    fh.write(out_chunk)
                    written += len(out_chunk)
                    job.add_bytes(len(out_chunk))
            if processor:
                processor.finalize()
        except BaseException:
            job.add_bytes(-(written + offset))
            if processor:
                part.unlink(missing_ok=True)
            raise

    expected = rf.size
    if expected is not None and part.stat().st_size != expected:
        got = part.stat().st_size
        job.add_bytes(-got)
        if got > expected or not rf.allow_resume:
            part.unlink(missing_ok=True)
        raise requests.ConnectionError(f"файл скачался не полностью ({got} из {expected})")

    if rf.extract_zip:
        try:
            safe_extract_zip(part, project_dir)
        finally:
            part.unlink(missing_ok=True)
    else:
        assert_no_symlinks(project_dir, target)
        part.replace(target)
    return "ok"


# --------------------------------------------------------------------------- #
# Движок очереди
# --------------------------------------------------------------------------- #
class Engine:
    def __init__(
        self,
        base_dir: Path,
        on_update: Callable[[Job], None] | None = None,
        link_workers: int = 2,
        file_workers: int = 3,
        *,
        allow_private: bool = False,
        history: History | None = None,
    ) -> None:
        from .providers import find_provider

        self._find = find_provider
        self.base_dir = base_dir
        self.on_update = on_update or (lambda job: None)
        self.link_workers = max(1, min(link_workers, 4))
        self.file_workers = max(1, min(file_workers, 8))
        self.allow_private = allow_private
        self.cancel = threading.Event()
        self.history = history or History()

    def stop(self) -> None:
        self.cancel.set()

    def run(self, jobs: list[Job]) -> None:
        self.cancel.clear()
        with ThreadPoolExecutor(self.link_workers, thread_name_prefix="nevod-link") as pool:
            list(pool.map(self._run_job, jobs))

    def _run_job(self, job: Job) -> None:
        if self.cancel.is_set():
            job.status = Status.CANCELLED
            self.on_update(job)
            return
        job.reset()
        provider = self._find(job.url)
        job.provider = provider.title
        job.status = Status.RESOLVING
        self.on_update(job)

        session = new_session()
        try:
            resolved = provider.resolve(job.url, session, allow_private=self.allow_private)
            if not resolved.files:
                raise LinkError("по ссылке пусто — нет ни одного файла")
            if len(resolved.files) > MAX_FILES_PER_JOB:
                raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")

            if resolved.project:
                job.project = safe_name(resolved.project)
                job.dest = self.history.project_dir(self.base_dir, job.url, resolved.project)
            else:
                job.dest = self.base_dir

            job.total_files = len(resolved.files)
            job.total_bytes = sum(f.size or 0 for f in resolved.files)
            job.status = Status.DOWNLOADING
            self.on_update(job)
            self._download_all(session, resolved.files, job)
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
            job.current = ""
            self.on_update(job)

    def _download_all(self, session: requests.Session, files: list[RemoteFile], job: Job) -> None:
        stop_ticker = threading.Event()

        def ticker() -> None:
            while not stop_ticker.wait(0.25):
                self.on_update(job)

        threading.Thread(target=ticker, daemon=True).start()
        assert job.dest is not None

        # Потокобезопасные HTTP-сессии (requests.Session не потокобезопасен при разделении)
        tls_local = threading.local()
        created_sessions: list[requests.Session] = []
        sess_lock = threading.Lock()

        def worker_session() -> requests.Session:
            s = getattr(tls_local, "session", None)
            if s is None:
                s = new_session()
                s.cookies.update(session.cookies)
                tls_local.session = s
                with sess_lock:
                    created_sessions.append(s)
            return s

        def one(rf: RemoteFile) -> None:
            if self.cancel.is_set():
                return
            job.current = rf.rel_path
            try:
                res = download_file(
                    worker_session(),
                    rf,
                    job.dest,
                    job,
                    self.cancel,
                    allow_private=self.allow_private,
                )
                with job._lock:
                    job.done_files += 1
                    job.skipped_files += int(res == "skip")
            except Cancelled:
                pass
            except LinkError as exc:
                with job._lock:
                    job.failed_files += 1
                    job.file_errors.append(f"{rf.rel_path}: {exc}")

        try:
            with ThreadPoolExecutor(self.file_workers, thread_name_prefix="nevod-file") as pool:
                list(pool.map(one, files))
        finally:
            stop_ticker.set()
            for s in created_sessions:
                s.close()

        if self.cancel.is_set() and job.done_files + job.failed_files < job.total_files:
            raise Cancelled
        if job.failed_files == 0:
            job.status = Status.DONE
        elif job.done_files == 0:
            job.status = Status.FAILED
            job.error = (
                job.file_errors[0].split(": ", 1)[-1]
                if len(job.file_errors) == 1
                else f"ни один файл не скачался ({job.file_errors[0]})"
            )
        else:
            job.status = Status.PARTIAL
            job.error = f"не скачалось файлов: {job.failed_files}"
