"""Gofile: публичные папки https://gofile.io/d/<id> (гостевой токен + рекурсивный обход)."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import requests

from ..constants import (
    GOFILE_ALLOWED_HOSTS,
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_FOLDER_DEPTH,
)
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

API_BASE = "https://api.gofile.io"
_CONTENT_RE = re.compile(r"/d/([A-Za-z0-9_-]{4,})")


class GofileProvider(Provider):
    title = "Gofile"
    hosts = ("gofile.io",)

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else GOFILE_ALLOWED_HOSTS
        m = _CONTENT_RE.search(urlparse(url).path)
        if not m:
            raise LinkError("неподдерживаемый формат ссылки Gofile (ожидается /d/ID)")
        content_id = m.group(1)

        token = self._guest_token(session, allow_private=allow_private, allowed_hosts=allowed)
        root = self._fetch_content(content_id, token, session, allow_private=allow_private, allowed_hosts=allowed)

        files: list[RemoteFile] = []
        visited = {root.get("id") or content_id}
        project = root.get("name") or f"Gofile_{content_id}"
        self._walk(
            root, "", token, session, files, visited, 0,
            allow_private=allow_private, allowed_hosts=allowed,
        )
        return Resolved(project, files)

    def _walk(
        self,
        node: dict,
        prefix: str,
        token: str,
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

        children = node.get("children") or {}
        if isinstance(children, dict):
            entries = list(children.values())
        elif isinstance(children, list):
            entries = children
        else:
            entries = []

        for item in entries:
            itype = item.get("type")
            name = item.get("name") or item.get("id") or "item"
            if itype == "folder":
                sub_id = item.get("id") or item.get("code")
                if not sub_id or sub_id in visited:
                    continue
                visited.add(sub_id)
                sub_node = item if item.get("children") else self._fetch_content(
                    sub_id, token, session, allow_private=allow_private, allowed_hosts=allowed_hosts
                )
                self._walk(
                    sub_node, f"{prefix}{name}/", token, session, out, visited, depth + 1,
                    allow_private=allow_private, allowed_hosts=allowed_hosts,
                )
            elif itype == "file":
                if len(out) >= MAX_FILES_PER_JOB:
                    raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")
                link = item.get("link")
                if not link:
                    continue
                validate_url(link, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
                size = int(item["size"]) if isinstance(item.get("size"), int) else None
                out.append(
                    RemoteFile(
                        rel_path=f"{prefix}{name}",
                        size=size,
                        url=link,
                        headers={"Cookie": f"accountToken={token}"},
                        allowed_hosts=allowed_hosts,
                    )
                )

    def _guest_token(
        self,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> str:
        try:
            resp = safe_request(
                session,
                "POST",
                f"{API_BASE}/accounts",
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                raw = read_limited_bytes(resp)
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("Gofile не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError("Gofile вернул некорректный ответ при создании сессии") from None

        token = (data.get("data") or {}).get("token")
        if data.get("status") != "ok" or not token:
            raise LinkError("не удалось получить гостевой токен Gofile")
        return str(token)

    def _fetch_content(
        self,
        content_id: str,
        token: str,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> dict:
        try:
            resp = safe_request(
                session,
                "GET",
                f"{API_BASE}/contents/{content_id}",
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                headers={"Authorization": f"Bearer {token}"},
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                raw = read_limited_bytes(resp)
                code = resp.status_code
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("Gofile не отвечает") from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError(f"Gofile вернул некорректный ответ (HTTP {code})") from None

        status = str(payload.get("status") or "")
        if status != "ok":
            if "notFound" in status or code == 404:
                raise LinkError("ссылка Gofile удалена или не существует")
            if "password" in status.lower() or "notPublic" in status:
                raise LinkError("папка Gofile защищена паролем или закрыта")
            raise LinkError(f"Gofile вернул ошибку: {status or code}")

        data = payload.get("data") or {}
        if data.get("passwordStatus") and data.get("passwordStatus") != "passwordOk":
            raise LinkError("папка Gofile защищена паролем")
        return data
