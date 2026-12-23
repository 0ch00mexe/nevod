"""Модуль безопасности Nevod.

Защищает от:
- SSRF (блокировка private/loopback/link-local/metadata IP, только http/https);
- небезопасных редиректов (повторная проверка каждого hop, запрет HTTPS -> HTTP);
- подмены серверов скачивания (whitelist доверенных доменов провайдера);
- Path Traversal и Symlink Escape (resolve + is_relative_to + проверка симлинков);
- Zip Slip и Zip Bomb при распаковке архивов;
- Unicode BiDi-спуфинга расширений (U+202E и др.) и зарезервированных имён Windows;
- утечки ключей расшифровки (#key у MEGA, токенов) в логах;
- небезопасных прав доступа к локальным конфигам (0700 / 0600 на POSIX);
- случайного запуска скачанных файлов вместо открытия папки.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests

from .constants import (
    CHUNK_SIZE,
    HTTP_TIMEOUT,
    MAX_METADATA_BYTES,
    MAX_REDIRECTS,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_RATIO,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    ZIP_RATIO_CHECK_THRESHOLD,
)


class SecurityError(Exception):
    """Заблокированное небезопасное действие с понятным описанием."""


# --------------------------------------------------------------------------- #
# Санитизация имён файлов и защита путей
# --------------------------------------------------------------------------- #
_BIDI_AND_CTRL_RE = re.compile(
    r"[\x00-\x1f\x7f"
    r"\u200e\u200f\u061c"
    r"\u202a-\u202e"
    r"\u2066-\u2069]"
)
_CROSS_BAD_CHARS_RE = re.compile(r'[<>:"/\\|?*]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_SENSITIVE_QUERY_KEYS = {"key", "token", "rlkey", "sig", "signature", "auth", "access_token", "st"}


def safe_name(name: str, *, max_bytes: int = 240) -> str:
    """Санитизирует один сегмент имени файла/папки кроссплатформенно (Linux/macOS/Windows).

    Удаляет управляющие и BiDi-символы, слеши, двоеточия (NTFS ADS),
    защищает от Windows-зарезервированных имён и ограничивает длину в UTF-8.
    """
    cleaned = _BIDI_AND_CTRL_RE.sub("", name or "")
    cleaned = _CROSS_BAD_CHARS_RE.sub("_", cleaned)
    cleaned = cleaned.rstrip(" .")

    if cleaned in ("", ".", ".."):
        return "_"

    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WIN_RESERVED:
        cleaned = "_" + cleaned

    encoded = cleaned.encode("utf-8")
    if len(encoded) > max_bytes:
        p = Path(cleaned)
        suffix = p.suffix
        suffix_bytes = suffix.encode("utf-8")
        if suffix and len(suffix_bytes) < max_bytes // 2:
            budget = max_bytes - len(suffix_bytes)
            base = p.stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip(" .")
            cleaned = (base or "_") + suffix
        else:
            cleaned = encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .") or "_"

    return cleaned


def safe_rel_path(rel: str) -> Path:
    """Превращает относительный путь из сети в безопасный Path без escape-сегментов."""
    normalized = (rel or "").replace("\\", "/")
    parts: list[str] = []
    for raw in normalized.split("/"):
        if raw in ("", "."):
            continue
        if raw == "..":
            raise SecurityError("обнаружена попытка выхода за пределы папки (..)")
        # Отсекаем Windows-буквы дисков вида C:
        if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
            raise SecurityError("обнаружен абсолютный путь Windows в имени файла")
        parts.append(safe_name(raw))
    if not parts:
        return Path("_")
    return Path(*parts)


def assert_no_symlinks(root: Path, target: Path) -> None:
    """Гарантирует, что ни один существующий сегмент между root и target не является симлинком."""
    root_abs = root.resolve()
    if root.is_symlink():
        raise SecurityError("базовая папка назначения не должна быть символической ссылкой")

    cur = root_abs
    try:
        rel = target.relative_to(root)
    except ValueError:
        try:
            rel = target.resolve().relative_to(root_abs)
        except ValueError as exc:
            raise SecurityError("путь выходит за пределы папки проекта") from exc

    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise SecurityError(f"обнаружена символическая ссылка на пути записи: {part}")


def resolve_safe_path(root: Path, rel: str | Path) -> Path:
    """Строго вычисляет целевой путь внутри root с защитой от Path Traversal и симлинков."""
    rel_path = safe_rel_path(rel) if isinstance(rel, str) else rel
    if rel_path.is_absolute():
        raise SecurityError("абсолютный путь файла запрещён")

    root_resolved = root.resolve()
    candidate = (root_resolved / rel_path).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise SecurityError("попытка записи за пределы папки проекта заблокирована")
    if candidate == root_resolved:
        raise SecurityError("путь файла совпадает с корневой папкой")

    assert_no_symlinks(root, root_resolved / rel_path)
    return candidate


# --------------------------------------------------------------------------- #
# Проверка URL, SSRF-защита и безопасные HTTP-запросы
# --------------------------------------------------------------------------- #
def _is_host_allowed(host: str, allowed_hosts: Iterable[str]) -> bool:
    h = host.lower().rstrip(".")
    for dom in allowed_hosts:
        d = dom.lower().rstrip(".")
        if h == d or h.endswith("." + d):
            return True
    return False


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_url(
    url: str,
    *,
    allow_private: bool = False,
    allowed_hosts: Iterable[str] | None = None,
    require_https: bool = False,
) -> str:
    """Проверяет URL на допустимую схему, отсутствие учётных данных, домен и SSRF."""
    if not url or any(ch in url for ch in ("\r", "\n", "\x00")):
        raise SecurityError("недопустимые символы в URL")

    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SecurityError(f"запрещённая схема URL: {scheme or '<пусто>'}")
    if require_https and scheme != "https":
        raise SecurityError("требуется защищённое соединение HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise SecurityError("учётные данные в URL (user:pass@host) запрещены")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise SecurityError("в URL не указан хост")

    if allowed_hosts is not None and not _is_host_allowed(host, allowed_hosts):
        raise SecurityError(f"недоверенный домен перенаправления/скачивания: {host}")

    if not allow_private:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            raise SecurityError(f"локальный адрес заблокирован (SSRF): {host}")
        # Если хост уже IP-адрес
        try:
            if _is_forbidden_ip(host):
                raise SecurityError(f"приватный/локальный IP заблокирован (SSRF): {host}")
        except ValueError:
            # Имя домена — проверяем DNS
            try:
                infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
            except socket.gaierror:
                # Ошибку DNS корректно обработает сам requests как «нет соединения»
                return url
            for info in infos:
                addr = info[4][0]
                if _is_forbidden_ip(addr):
                    raise SecurityError(f"домен {host} ведёт на внутренний IP ({addr}) — заблокировано")

    return url


def safe_request(
    session: requests.Session,
    method: str,
    url: str,
    *,
    allow_private: bool = False,
    allowed_hosts: Iterable[str] | None = None,
    require_https: bool = False,
    max_redirects: int = MAX_REDIRECTS,
    headers: dict[str, str] | None = None,
    stream: bool = False,
    timeout: tuple[int, int] = HTTP_TIMEOUT,
    **kwargs,
) -> requests.Response:
    """Выполняет HTTP-запрос с ручной проверкой каждого редиректа (SSRF + HTTPS downgrade)."""
    current_url = validate_url(
        url,
        allow_private=allow_private,
        allowed_hosts=allowed_hosts,
        require_https=require_https,
    )
    req_headers = dict(headers or {})
    cur_method = method.upper()
    cur_kwargs = dict(kwargs)
    started_https = urlparse(current_url).scheme.lower() == "https"

    for _ in range(max_redirects + 1):
        resp = session.request(
            cur_method,
            current_url,
            headers=req_headers,
            stream=stream,
            timeout=timeout,
            allow_redirects=False,
            verify=True,
            **cur_kwargs,
        )
        if resp.is_redirect or resp.is_permanent_redirect:
            location = resp.headers.get("Location")
            if not location:
                return resp
            next_url = urljoin(current_url, location)
            resp.close()

            prev_origin = (urlparse(current_url).scheme.lower(), (urlparse(current_url).hostname or "").lower())
            next_parsed = urlparse(next_url)
            next_scheme = (next_parsed.scheme or "").lower()
            if started_https and next_scheme == "http":
                raise SecurityError("заблокировано небезопасное понижение протокола HTTPS → HTTP")

            validate_url(
                next_url,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                require_https=require_https or started_https,
            )

            next_origin = (next_scheme, (next_parsed.hostname or "").lower())
            if next_origin != prev_origin:
                req_headers.pop("Authorization", None)
                req_headers.pop("Cookie", None)

            if resp.status_code in (301, 302, 303) and cur_method not in ("GET", "HEAD"):
                cur_method = "GET"
                cur_kwargs.pop("data", None)
                cur_kwargs.pop("json", None)

            current_url = next_url
            continue
        return resp

    raise SecurityError("превышено максимальное число перенаправлений")


def read_limited_bytes(resp: requests.Response, max_bytes: int = MAX_METADATA_BYTES) -> bytes:
    """Читает тело ответа с жёстким лимитом размера (защита от OOM DoS)."""
    buf = bytearray()
    for chunk in resp.iter_content(65536):
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            raise SecurityError(f"ответ сервера превысил безопасный лимит ({max_bytes // (1024 * 1024)} МБ)")
        buf.extend(chunk)
    return bytes(buf)


# --------------------------------------------------------------------------- #
# Безопасная распаковка ZIP (Zip Slip + Symlinks + Zip Bomb)
# --------------------------------------------------------------------------- #
def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    """Корректно декодирует имена файлов из старых Windows/DOS ZIP-архивов (CP866/UTF-8 без флага 0x800)."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for enc in ("utf-8", "cp866"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return name


def safe_extract_zip(archive: Path, dest: Path) -> None:
    """Распаковывает ZIP в dest с проверкой Zip Slip, симлинков и zip-бомб."""
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise SecurityError("сервис отдал повреждённый ZIP-архив") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise SecurityError(f"в архиве слишком много элементов (>{MAX_ZIP_ENTRIES})")

        entries = [(i, _decode_zip_name(i)) for i in infos]
        names = [fname for _, fname in entries if fname.strip("/")]
        tops = {n.strip("/").split("/")[0] for n in names}
        strip = (
            len(tops) == 1
            and tops == {dest.name}
            and all("/" in n.strip("/") or n.endswith("/") for n in names)
        )

        dest.mkdir(parents=True, exist_ok=True)
        total_out = 0
        total_comp = 0

        for info, fname in entries:
            # Отбрасываем символические ссылки внутри архива (Unix S_IFLNK)
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise SecurityError(f"в архиве обнаружена символическая ссылка: {fname}")

            rel = fname.strip("/")
            if not rel:
                continue
            if strip:
                rel = rel.split("/", 1)[1] if "/" in rel else ""
                if not rel:
                    continue

            out = resolve_safe_path(dest, rel)
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
                continue

            out.parent.mkdir(parents=True, exist_ok=True)
            assert_no_symlinks(dest, out)
            total_comp += max(info.compress_size, 1)

            with zf.open(info) as src, open(out, "wb") as dst:
                while True:
                    chunk = src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_out += len(chunk)
                    if total_out > MAX_ZIP_UNCOMPRESSED_BYTES:
                        raise SecurityError("архив превысил лимит распаковки (подозрение на zip-бомбу)")
                    if total_out > ZIP_RATIO_CHECK_THRESHOLD and (total_out / total_comp) > MAX_ZIP_RATIO:
                        raise SecurityError("аномальная степень сжатия архива (подозрение на zip-бомбу)")
                    dst.write(chunk)


# --------------------------------------------------------------------------- #
# Приватность: редактирование чувствительных URL, права файлов, безопасное открытие
# --------------------------------------------------------------------------- #
def redact_url(url: str) -> str:
    """Скрывает ключи расшифровки (#key) и секретные токены в query для безопасных логов."""
    parsed = urlparse(url)
    frag = "[REDACTED]" if parsed.fragment else ""
    if parsed.query:
        redacted_q = [
            (k, "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        ]
        query = urlencode(redacted_q)
    else:
        query = ""
    return urlunparse(parsed._replace(query=query, fragment=frag))


def secure_mkdir(path: Path) -> None:
    """Создаёт каталог конфига с правами 0700 на POSIX."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def secure_write_text(path: Path, content: str) -> None:
    """Атомарно записывает конфиг/историю с правами 0600 на POSIX."""
    secure_mkdir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if os.name == "posix":
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
    else:
        tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def open_directory_safely(path: Path) -> None:
    """Открывает ТОЛЬКО существующую директорию в системном файловом менеджере.

    Никогда не открывает произвольные файлы (защита от случайного запуска скачанных .exe/.sh/.desktop).
    """
    resolved = path.resolve()
    if not resolved.exists() or not resolved.is_dir() or path.is_symlink():
        raise SecurityError("можно открывать только существующую локальную папку")

    if sys.platform.startswith("win"):
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(resolved)], shell=False)
    else:
        subprocess.Popen(["xdg-open", str(resolved)], shell=False)
