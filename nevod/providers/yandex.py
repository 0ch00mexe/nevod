"""Яндекс Диск: https://disk.yandex.ru/d/..., /i/..., yadi.sk/..."""

from __future__ import annotations

import json

import requests

from ..constants import (
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_FOLDER_DEPTH,
    YANDEX_ALLOWED_HOSTS,
)
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

API = "https://cloud-api.yandex.net/v1/disk/public/resources"
PAGE = 500


class YandexDiskProvider(Provider):
    title = "Яндекс Диск"
    hosts = (
        "disk.yandex.ru",
        "disk.yandex.com",
        "disk.yandex.by",
        "disk.yandex.kz",
        "disk.yandex.com.tr",
        "disk.360.yandex.ru",
        "yadi.sk",
    )

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else YANDEX_ALLOWED_HOSTS
        root = self._get(session, API, allow_private=allow_private, allowed_hosts=allowed, public_key=url, limit=PAGE)
        if root.get("type") == "file":
            return Resolved(
                None,
                [self._file(session, url, root, root.get("name", "file"), allow_private=allow_private, allowed_hosts=allowed)],
            )
        files: list[RemoteFile] = []
        visited = {root.get("path", "/")}
        self._walk(session, url, root, "", files, visited, 0, allow_private=allow_private, allowed_hosts=allowed)
        return Resolved(root.get("name") or "YandexDisk", files)

    def _walk(
        self,
        session: requests.Session,
        key: str,
        node: dict,
        prefix: str,
        out: list[RemoteFile],
        visited: set[str],
        depth: int,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> None:
        if depth > MAX_FOLDER_DEPTH:
            raise SecurityError(f"превышена максимальная глубина вложенности папок ({MAX_FOLDER_DEPTH})")

        offset = 0
        emb = node.get("_embedded") or {}
        while True:
            items = emb.get("items") or []
            for it in items:
                rel = prefix + it.get("name", "")
                if it.get("type") == "dir":
                    sub_path = it.get("path")
                    if not sub_path or sub_path in visited:
                        continue
                    visited.add(sub_path)
                    sub = self._get(
                        session, API, allow_private=allow_private, allowed_hosts=allowed_hosts,
                        public_key=key, path=sub_path, limit=PAGE,
                    )
                    self._walk(
                        session, key, sub, rel + "/", out, visited, depth + 1,
                        allow_private=allow_private, allowed_hosts=allowed_hosts,
                    )
                else:
                    if len(out) >= MAX_FILES_PER_JOB:
                        raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")
                    out.append(self._file(session, key, it, rel, allow_private=allow_private, allowed_hosts=allowed_hosts))
            offset += len(items)
            total = int(emb.get("total", 0))
            if not items or offset >= total:
                break
            page = self._get(
                session, API, allow_private=allow_private, allowed_hosts=allowed_hosts,
                public_key=key, path=node.get("path", "/"), limit=PAGE, offset=offset,
            )
            emb = page.get("_embedded") or {}

    def _file(
        self,
        session: requests.Session,
        key: str,
        item: dict,
        rel: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> RemoteFile:
        path = item.get("path")

        def get_url(s: requests.Session) -> str:
            params = {"public_key": key}
            if path and path != "/":
                params["path"] = path
            data = self._get(s, API + "/download", allow_private=allow_private, allowed_hosts=allowed_hosts, **params)
            href = data.get("href")
            if not href:
                raise LinkError("Яндекс Диск не выдал ссылку для скачивания")
            validate_url(href, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
            return href

        return RemoteFile(rel_path=rel, size=item.get("size"), get_url=get_url, allowed_hosts=allowed_hosts)

    def _get(
        self,
        session: requests.Session,
        url: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
        **params,
    ) -> dict:
        try:
            resp = safe_request(
                session,
                "GET",
                url,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                params=params,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                raw = read_limited_bytes(resp)
                code = resp.status_code
                ok = resp.ok
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("Яндекс Диск не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError(f"Яндекс Диск вернул некорректный ответ (HTTP {code})") from None

        if ok:
            return data
        err = data.get("error", "")
        if code == 404 or "NotFound" in err:
            raise LinkError("ссылка удалена или не существует")
        if "Limit" in err or code == 429:
            raise LinkError("у владельца исчерпан лимит скачиваний Яндекс Диска — попробуйте позже")
        if code == 403:
            raise LinkError("доступ по ссылке закрыт")
        raise LinkError(data.get("message") or data.get("description") or f"ошибка HTTP {code}")
