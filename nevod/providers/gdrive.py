"""Google Диск: публичные папки, отдельные файлы и Google Docs/Sheets/Slides."""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from ..constants import (
    GDRIVE_ALLOWED_HOSTS,
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_FOLDER_DEPTH,
)
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

_FILE_RE = re.compile(r"/file/d/([A-Za-z0-9_-]{10,})")
_FOLDER_RE = re.compile(r"/folders/([A-Za-z0-9_-]{10,})")
_DOC_RE = re.compile(r"/(document|spreadsheets|presentation)/d/([A-Za-z0-9_-]{10,})")

_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_ENTRY_RE = re.compile(
    r'class="flip-entry"[^>]*id="entry-([^"]+)"[^>]*>.*?'
    r'<a[^>]+href="([^"]+)"[^>]*>.*?'
    r'class="flip-entry-title">([^<]+)<',
    re.S,
)

_DOC_EXPORT = {
    "document": ("docx", "https://docs.google.com/document/d/{id}/export?format=docx"),
    "spreadsheets": ("xlsx", "https://docs.google.com/spreadsheets/d/{id}/export?format=xlsx"),
    "presentation": ("pptx", "https://docs.google.com/presentation/d/{id}/export?format=pptx"),
}


class GoogleDriveProvider(Provider):
    title = "Google Диск"
    hosts = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com")

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else GDRIVE_ALLOWED_HOSTS

        m = _FOLDER_RE.search(url)
        if m:
            return self._resolve_folder(m.group(1), session, allow_private=allow_private, allowed_hosts=allowed)

        m = _DOC_RE.search(url)
        if m:
            kind, doc_id = m.group(1), m.group(2)
            ext, tmpl = _DOC_EXPORT[kind]
            return Resolved(
                None,
                [
                    RemoteFile(
                        rel_path=f"{doc_id}.{ext}",
                        url=tmpl.format(id=doc_id),
                        name_from_response=True,
                        allowed_hosts=allowed,
                    )
                ],
            )

        file_id = self._extract_file_id(url)
        if not file_id:
            raise LinkError("не удалось найти ID файла или папки в ссылке Google Диска")

        return Resolved(
            None,
            [
                RemoteFile(
                    rel_path=file_id,
                    get_url=lambda fid=file_id: self._direct_file_url(
                        fid, session, allow_private=allow_private, allowed_hosts=allowed
                    ),
                    name_from_response=True,
                    allowed_hosts=allowed,
                )
            ],
        )

    @staticmethod
    def _extract_file_id(url: str) -> str | None:
        m = _FILE_RE.search(url)
        if m:
            return m.group(1)
        qs = parse_qs(urlparse(url).query)
        if "id" in qs and qs["id"]:
            return qs["id"][0]
        return None

    def _resolve_folder(
        self,
        folder_id: str,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> Resolved:
        title, entries = self._fetch_folder_entries(
            folder_id, session, allow_private=allow_private, allowed_hosts=allowed_hosts
        )
        files: list[RemoteFile] = []
        self._walk_folder(
            entries, "", session, files, visited={folder_id}, depth=0,
            allow_private=allow_private, allowed_hosts=allowed_hosts,
        )
        return Resolved(title or f"GoogleDrive_{folder_id[:8]}", files)

    def _fetch_folder_entries(
        self,
        folder_id: str,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> tuple[str, list[tuple[str, str, str]]]:
        view_url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
        try:
            resp = safe_request(
                session,
                "GET",
                view_url,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                if resp.status_code == 404:
                    raise LinkError("папка удалена или не существует")
                if resp.status_code in (401, 403) or "accounts.google.com" in resp.url:
                    raise LinkError("доступ к папке закрыт (нужен вход в Google-аккаунт)")
                if not resp.ok:
                    raise LinkError(f"Google Диск вернул ошибку HTTP {resp.status_code}")
                text = read_limited_bytes(resp).decode("utf-8", errors="replace")
        except (LinkError, SecurityError):
            raise
        except requests.RequestException as exc:
            raise LinkError("Google Диск не отвечает") from exc

        tm = _TITLE_RE.search(text)
        title = html.unescape(tm.group(1)).strip() if tm else ""
        if title.endswith(" - Google Drive"):
            title = title[: -len(" - Google Drive")].strip()

        entries: list[tuple[str, str, str]] = []
        for entry_id, href, raw_name in _ENTRY_RE.findall(text):
            entries.append((entry_id, html.unescape(href), html.unescape(raw_name).strip()))
        return title, entries

    def _walk_folder(
        self,
        entries: list[tuple[str, str, str]],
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

        for entry_id, href, name in entries:
            rel = f"{prefix}{name}"
            fm = _FOLDER_RE.search(href)
            if fm:
                sub_id = fm.group(1)
                if sub_id in visited:
                    continue
                visited.add(sub_id)
                _, sub_entries = self._fetch_folder_entries(
                    sub_id, session, allow_private=allow_private, allowed_hosts=allowed_hosts
                )
                self._walk_folder(
                    sub_entries, rel + "/", session, out, visited, depth + 1,
                    allow_private=allow_private, allowed_hosts=allowed_hosts,
                )
                continue

            if len(out) >= MAX_FILES_PER_JOB:
                raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")

            dm = _DOC_RE.search(href)
            if dm:
                kind, doc_id = dm.group(1), dm.group(2)
                ext, tmpl = _DOC_EXPORT[kind]
                doc_rel = rel if rel.lower().endswith(f".{ext}") else f"{rel}.{ext}"
                out.append(RemoteFile(rel_path=doc_rel, url=tmpl.format(id=doc_id), allowed_hosts=allowed_hosts))
                continue

            fid = self._extract_file_id(href) or entry_id
            out.append(
                RemoteFile(
                    rel_path=rel,
                    get_url=lambda _fid=fid: self._direct_file_url(
                        _fid, session, allow_private=allow_private, allowed_hosts=allowed_hosts
                    ),
                    allowed_hosts=allowed_hosts,
                )
            )

    @staticmethod
    def _direct_file_url(
        file_id: str,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> str:
        url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
        try:
            resp = safe_request(
                session,
                "GET",
                url,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                stream=True,
                timeout=HTTP_TIMEOUT,
            )
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("Google Диск не отвечает") from exc

        with resp:
            if resp.status_code == 404:
                raise LinkError("файл удалён или не существует")
            if resp.status_code in (401, 403) or "accounts.google.com" in resp.url:
                raise LinkError("доступ к файлу закрыт владельцем")
            ctype = resp.headers.get("Content-Type", "").lower()
            attach = "attachment" in resp.headers.get("Content-Disposition", "").lower()
            if "text/html" not in ctype or attach:
                return resp.url

            body = read_limited_bytes(resp).decode("utf-8", errors="replace")
            if "Quota exceeded" in body or "too many users have viewed or downloaded" in body:
                raise LinkError("исчерпан суточный лимит скачиваний Google Диска для этого файла")
            action_m = re.search(r'<form[^>]+action="([^"]+)"', body)
            inputs = re.findall(r'<input[^>]+type="hidden"[^>]+name="([^"]+)"[^>]+value="([^"]*)"', body)
            if action_m and inputs:
                action = html.unescape(action_m.group(1))
                params = {k: html.unescape(v) for k, v in inputs}
                sep = "&" if "?" in action else "?"
                confirmed = f"{action}{sep}{urlencode(params)}"
                validate_url(confirmed, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
                return confirmed
            raise LinkError("Google Диск не отдал файл (закрыт доступ или требуется вход)")
