"""MediaFire: одиночные файлы (/file/...) и публичные папки (/folder/...) через API 1.5."""

from __future__ import annotations

import html
import json
import re
from urllib.parse import urlparse

import requests

from ..constants import (
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_FOLDER_DEPTH,
    MEDIAFIRE_ALLOWED_HOSTS,
)
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

API_BASE = "https://www.mediafire.com/api/1.5"

_FOLDER_KEY_RE = re.compile(r"/folder/([A-Za-z0-9]+)")
_DL_BTN_RE = re.compile(r'id="downloadButton"[^>]+href="(https?://[^"]+)"', re.I)
_DL_BTN_ALT_RE = re.compile(r'href="(https?://download\d*\.mediafire\.com/[^"]+)"', re.I)


class MediaFireProvider(Provider):
    title = "MediaFire"
    hosts = ("mediafire.com",)

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else MEDIAFIRE_ALLOWED_HOSTS
        fm = _FOLDER_KEY_RE.search(urlparse(url).path)
        if fm:
            return self._resolve_folder(fm.group(1), session, allow_private=allow_private, allowed_hosts=allowed)

        # Одиночный файл
        direct, name = self._extract_file_link(url, session, allow_private=allow_private, allowed_hosts=allowed)
        return Resolved(
            None,
            [
                RemoteFile(
                    rel_path=name,
                    url=direct,
                    name_from_response=True,
                    allowed_hosts=allowed,
                )
            ],
        )

    def _resolve_folder(
        self,
        folder_key: str,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> Resolved:
        info = self._api(
            session, "folder/get_info.php", allow_private=allow_private, allowed_hosts=allowed_hosts,
            folder_key=folder_key,
        )
        folder_name = (info.get("folder_info") or {}).get("name") or f"MediaFire_{folder_key}"
        files: list[RemoteFile] = []
        visited = {folder_key}
        self._walk_folder(
            folder_key, "", session, files, visited, 0,
            allow_private=allow_private, allowed_hosts=allowed_hosts,
        )
        return Resolved(folder_name, files)

    def _walk_folder(
        self,
        folder_key: str,
        prefix: str,
        session: requests.Session,
        out: list[RemoteFile],
        visited: set[str],
        depth: int,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> None:
        if depth > MAX_FOLDER_DEPTH:
            raise SecurityError(f"превышена максимальная глубина вложенности папок ({MAX_FOLDER_DEPTH})")

        # 1. Файлы в текущей папке (с пагинацией по chunk)
        chunk = 1
        while True:
            data = self._api(
                session, "folder/get_content.php", allow_private=allow_private, allowed_hosts=allowed_hosts,
                folder_key=folder_key, content_type="files", chunk=chunk,
            )
            fc = data.get("folder_content") or {}
            items = fc.get("files") or []
            for it in items:
                if len(out) >= MAX_FILES_PER_JOB:
                    raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")
                name = it.get("filename") or it.get("quickkey") or "file"
                size_raw = it.get("size")
                size = int(size_raw) if str(size_raw or "").isdigit() else None
                page_url = (it.get("links") or {}).get("normal_download") or f"https://www.mediafire.com/file/{it['quickkey']}/"
                out.append(
                    RemoteFile(
                        rel_path=f"{prefix}{name}",
                        size=size,
                        get_url=lambda s, _u=page_url: self._extract_file_link(
                            _u, s, allow_private=allow_private, allowed_hosts=allowed_hosts
                        )[0],
                        allowed_hosts=allowed_hosts,
                    )
                )
            if fc.get("more_chunks") != "yes" or not items:
                break
            chunk += 1

        # 2. Подпапки
        chunk = 1
        while True:
            data = self._api(
                session, "folder/get_content.php", allow_private=allow_private, allowed_hosts=allowed_hosts,
                folder_key=folder_key, content_type="folders", chunk=chunk,
            )
            fc = data.get("folder_content") or {}
            folders = fc.get("folders") or []
            for sub in folders:
                sub_key = sub.get("folderkey")
                if not sub_key or sub_key in visited:
                    continue
                visited.add(sub_key)
                sub_name = sub.get("name") or sub_key
                self._walk_folder(
                    sub_key, f"{prefix}{sub_name}/", session, out, visited, depth + 1,
                    allow_private=allow_private, allowed_hosts=allowed_hosts,
                )
            if fc.get("more_chunks") != "yes" or not folders:
                break
            chunk += 1

    def _extract_file_link(
        self,
        page_url: str,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> tuple[str, str]:
        try:
            resp = safe_request(
                session,
                "GET",
                page_url,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                if resp.status_code == 404:
                    raise LinkError("файл MediaFire удалён или не существует")
                if not resp.ok:
                    raise LinkError(f"MediaFire вернул HTTP {resp.status_code}")
                body = read_limited_bytes(resp).decode("utf-8", errors="replace")
        except (LinkError, SecurityError):
            raise
        except requests.RequestException as exc:
            raise LinkError("MediaFire не отвечает") from exc

        m = _DL_BTN_RE.search(body) or _DL_BTN_ALT_RE.search(body)
        if not m:
            raise LinkError("не удалось получить прямую ссылку MediaFire (файл удалён или закрыт)")
        direct = html.unescape(m.group(1))
        validate_url(direct, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
        name = urlparse(direct).path.rsplit("/", 1)[-1] or "mediafire_file"
        return direct, name

    def _api(
        self,
        session: requests.Session,
        endpoint: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
        **params,
    ) -> dict:
        params.setdefault("response_format", "json")
        try:
            resp = safe_request(
                session,
                "GET",
                f"{API_BASE}/{endpoint}",
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                params=params,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                raw = read_limited_bytes(resp)
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("MediaFire API не отвечает") from exc

        try:
            payload = json.loads(raw.decode("utf-8")).get("response") or {}
        except (ValueError, UnicodeDecodeError):
            raise LinkError("MediaFire вернул некорректный ответ") from None

        if payload.get("result") != "Success":
            code = payload.get("error")
            if code in (110, 112, 114, 129):
                raise LinkError("папка MediaFire удалена или не существует")
            raise LinkError(payload.get("message") or f"ошибка MediaFire ({code})")
        return payload
